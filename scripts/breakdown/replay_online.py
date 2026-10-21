#!/usr/bin/env python3
"""Replay a real raw trace through production Rust transition code and compare offline oracle.

The host harness supplies Mutex-backed fixed task slots and a recorded clock;
it compiles the unchanged production aggregate_charge/aggregate_event functions.
It checks phase totals, operation/error counts, scope and off-CPU accounting.
"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
from account import account, PHASES
from corten_events import normalize
from corten_aggregate import summarize


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('raw', type=Path)
    ap.add_argument('--tree', type=Path, default=Path(__file__).resolve().parents[2] / 'cortenmm-adv')
    ap.add_argument('--output', type=Path, required=True)
    a = ap.parse_args()
    meta, events = normalize(a.raw.read_text(), {})
    expected = account(meta, events)
    source = (a.tree / 'ostd/src/mm/breakdown.rs').read_text()
    enum = source[source.index('pub enum Phase {'):source.index('\nimpl Phase {')]
    implementation = source[source.index('fn aggregate_charge('):source.index('fn aggregate_snapshot(')]
    module = (a.tree / 'ostd/src/mm/breakdown/aggregate.rs').resolve()
    harness = '''#![allow(dead_code)]
use std::{sync::{Mutex, OnceLock, atomic::{AtomicU64,Ordering}},io::{self,BufRead}};
#[derive(Clone,Copy)] #[repr(u8)]
''' + enum + '\n#[path=' + json.dumps(str(module)) + '] mod aggregate;\n' + '''
use aggregate::{TaskState,CpuState,TASK_SLOTS};
struct Buffer { initial: Option<(u64,u64,u8)>, aggregate: CpuState }
static BEGIN: AtomicU64 = AtomicU64::new(0);
static TASKS: OnceLock<Vec<Mutex<TaskState>>> = OnceLock::new();
fn with_task<R>(tid:u64, f:impl FnOnce(&mut TaskState)->R)->Option<R> {
 if tid==0 {return None;} let mut t=TASKS.get().unwrap()[tid as usize % TASK_SLOTS].lock().unwrap();
 if t.tid==0 {*t=TaskState::new(tid);} if t.tid!=tid {return None;} Some(f(&mut t))
}
''' + implementation + r'''
fn main() {
 let args:Vec<_>=std::env::args().collect();
 let n:usize=args[1].parse().unwrap(); let root:u64=args[2].parse().unwrap();
 let begin:u64=args[3].parse().unwrap(); let end:u64=args[4].parse().unwrap();
 TASKS.set((0..TASK_SLOTS).map(|_|Mutex::new(TaskState::new(0))).collect()).ok().unwrap();
 with_task(root,|t|t.scoped=true);
 let mut cpus:Vec<_>=(0..n).map(|_|Buffer{initial:None,aggregate:CpuState::new()}).collect();
 let phases=[Phase::User,Phase::Mmap,Phase::PageFault,Phase::Munmap,Phase::Madvise,Phase::Mprotect,Phase::Scheduler,Phase::Interrupt,Phase::OtherKernel,Phase::Unknown];
 for line in io::stdin().lock().lines() {
  let l=line.unwrap();let x:Vec<_>=l.split_whitespace().collect();
  let cpu:usize=x[0].parse().unwrap();let ts:u64=x[1].parse().unwrap();let tid:u64=x[3].parse().unwrap();
  let other:u64=x[4].parse().unwrap();let phase:usize=x[5].parse().unwrap();
  if BEGIN.load(Ordering::Relaxed)==0 && ts>=begin {
   BEGIN.store(begin,Ordering::Relaxed);for c in &mut cpus {c.aggregate.last=begin;}
  }
  if x[2]=="snapshot" {cpus[cpu].initial=Some((ts,tid,other as u8));}
  else {aggregate_event(&mut cpus[cpu],cpu,ts,x[2],tid,other,phases[phase],x[6]=="1");}
 }
 for (i,c) in cpus.iter_mut().enumerate() {
  aggregate_charge(&mut c.aggregate,end);let c=&c.aggregate;
  println!("{{\"type\":\"aggregate_cpu\",\"cpu\":{},\"exclusive\":{:?},\"inclusive\":{:?},\"entries\":{:?},\"failures\":{:?},\"idle_ns\":{},\"unrelated_ns\":{},\"unscoped_irq_ns\":{},\"invalid\":{},\"events\":{}}}",i,c.exclusive,c.inclusive,c.entries,c.failures,c.idle,c.unrelated,c.unscoped_irq,c.invalid,c.events);
 }
 let(mut count,mut off,mut depth)=(0,0,0);
 for t in TASKS.get().unwrap(){let t=t.lock().unwrap();if !t.scoped{continue;}count+=1;off+=t.off_ns;
  if t.alive {if let Some(s)=t.off_start {off+=end.saturating_sub(s.max(begin));}}depth+=t.depth;
 }
 println!("{{\"type\":\"aggregate_tasks\",\"scoped_tasks\":{},\"offcpu_ns\":{},\"open_stack_entries\":{}}}",count,off,depth);
}
'''
    lines = []
    for e in events:
        if e['event'] in ('invalid', 'lost'):
            raise ValueError('raw oracle must be a valid loss-free trace')
        tid = e.get('tid', 0) or 0
        other = e.get('other_tid', 0) or 0
        if e['event'] == 'snapshot': other = e.get('irq_depth', 0)
        elif e['event'] == 'switch': tid, other = e['prev_tid'] or 0, e['next_tid'] or 0
        elif e['event'] == 'fork': other = e['child_tid']
        lines.append(f"{e['cpu']} {e['ts_ns']} {e['event']} {tid} {other} {PHASES.index(e.get('phase','unknown'))} {int(e.get('error',False))}\n")
    with tempfile.TemporaryDirectory(prefix='online-replay-') as tmp:
        tmp = Path(tmp)
        (tmp/'main.rs').write_text(harness)
        subprocess.run(['rustc', '--edition=2024', '-O', str(tmp/'main.rs'), '-o', str(tmp/'replay')], check=True)
        raw = subprocess.check_output([str(tmp/'replay'),str(len(meta['scope']['cpu_ids'])),
            str(meta['scope']['root_tid']),str(meta['window']['begin_ns']),str(meta['window']['end_ns'])],
            input=''.join(lines), text=True)
    header = dict(type='aggregate_header', schema_version=1, epoch=1, begin_ns=meta['window']['begin_ns'],
        end_ns=meta['window']['end_ns'], root_tid=meta['scope']['root_tid'], cpu_count=len(meta['scope']['cpu_ids']),
        complete_hooks=True, start_rendezvous_complete=True, clock='recorded_ns', task_slots=65536)
    actual = summarize(json.dumps(header)+'\n'+raw, {})
    mismatches = []
    for actual_p, expected_p in zip(actual['phases'], expected['phases']):
        if actual_p != expected_p: mismatches.append(dict(phase=actual_p['id'], actual=actual_p, expected=expected_p))
    for key in ('active_cpu_ns','idle_cpu_ns','unrelated_cpu_ns','offcpu_ns','capacity_cpu_ns'):
        if actual['accounting'][key] != expected['accounting'][key]:
            mismatches.append(dict(key=key,actual=actual['accounting'][key],expected=expected['accounting'][key]))
    result=dict(raw=str(a.raw),events=len(events),oracle_validity=expected['validity'],
                online_validity=actual['validity'],online_errors=actual['invalid_reasons'],mismatches=mismatches)
    a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
    return int(bool(mismatches or expected['validity']!='valid' or actual['validity']!='valid'))

if __name__=='__main__': raise SystemExit(main())
