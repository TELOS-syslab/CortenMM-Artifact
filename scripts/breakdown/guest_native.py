#!/usr/bin/env python3
"""Small whole-process native breakdown batch; input preparation is outside windows."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import time


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--system',choices=['linux','adv','rw'],required=True)
    ap.add_argument('--output',type=Path,default=Path('/results/native'))
    ap.add_argument('--threads',type=int,default=1)
    ap.add_argument('--frequency',type=int,default=199)
    ap.add_argument('--collector-state', choices=['pair','disabled','inactive','active'], default='pair')
    ap.add_argument('--purpose', choices=['diagnostic','main','breakdown','overhead'], default='diagnostic')
    ap.add_argument('--jvm-launches',type=int,default=1, help='distinct whole-process windows within this boot')
    ap.add_argument('--jvm-min-samples',type=int,default=0)
    ap.add_argument('--jvm-max-launches',type=int,default=200)
    ap.add_argument('--workload-timeout',type=int,default=1200)
    ap.add_argument('--trial-id',default=None)
    ap.add_argument('--repetition',type=int,default=None)
    ap.add_argument('--workloads',nargs='+',choices=['jvm','metis','dedup-pt','psearchy-pt','dedup-tc','psearchy-tc'])
    a=ap.parse_args()
    if min(a.threads,a.jvm_launches,a.frequency,a.workload_timeout) < 1:
        ap.error('threads, launches, frequency and timeout must be positive')
    if a.purpose == 'main' and a.collector_state != 'disabled':
        ap.error('main timing requires feature-disabled kernel and no collector')
    if a.purpose == 'breakdown' and a.collector_state != 'active':
        ap.error('breakdown requires active collection')
    if a.system != 'linux':
        hooks_present = Path('/proc/breakdown-counters').exists()
        if a.collector_state == 'disabled' and hooks_present:
            ap.error('feature-disabled trial unexpectedly exposes breakdown hooks')
        if a.collector_state in ('inactive','active','pair') and not hooks_present:
            ap.error('feature-enabled trial lacks breakdown hooks')
    if a.jvm_min_samples < 0 or a.jvm_max_launches < a.jvm_launches:
        ap.error('nonnegative sample target and max launches >= requested launches required')
    adaptive = a.system == 'linux' and a.collector_state == 'active' and a.jvm_min_samples > 0
    launch_limit = a.jvm_max_launches if adaptive else a.jvm_launches
    states = ['inactive','active'] if a.collector_state == 'pair' else [a.collector_state]
    a.output.mkdir(parents=True,exist_ok=False)
    collector=Path(__file__).resolve().parent
    source=Path('/benchmark/bin/vm_scale_bench_data')
    shutil.copyfile(source/'800MB.txt','/root/800MB.txt')
    shutil.copytree(source/'linux-2.6.35','/root/linux-2.6.35',dirs_exist_ok=True)
    index=Path('/benchmark/bin/psearchy/linux_files_index')
    def digest(path):
        h=hashlib.sha256()
        with Path(path).open('rb') as f:
            for chunk in iter(lambda:f.read(1024**2),b''):h.update(chunk)
        return h.hexdigest()
    inputs={str(p):digest(p) for p in [Path('/root/800MB.txt'),index,Path('/test/scale/jvm_thread.class')]}
    corpus = []
    for parent, dirs, files in os.walk('/root/linux-2.6.35'):
        dirs.sort()
        for name in sorted(files):
            path = Path(parent)/name
            if path.is_file(): corpus.append([str(path.relative_to('/root/linux-2.6.35')),digest(path)])
    corpus_bytes = (json.dumps(corpus, separators=(',', ':'))+'\n').encode()
    (a.output/'corpus-sha256.json').write_bytes(corpus_bytes)
    inputs['linux-2.6.35/corpus-sha256.json'] = hashlib.sha256(corpus_bytes).hexdigest()
    commands=[('jvm',['/usr/lib/jvm/lib/openjdk/bin/java','-Xmx16384m','-Xms1m','-cp','/test/scale/','jvm_thread',str(a.threads)]),
              ('metis',['/benchmark/bin/metis/wrmem','-s','1600','-p',str(a.threads)]),
              ('dedup-pt',['/benchmark/bin/dedup/dedup','-c','-p','-v','-t',str(a.threads),'-i','/root/800MB.txt','-o','/tmp/output.dat.ddp']),
              ('psearchy-pt',['/bin/sh','-c',f'exec /benchmark/bin/psearchy/pedsort -t /benchmark/test_db/db -c {a.threads} -m 512 < /benchmark/bin/psearchy/linux_files_index'])]
    commands.extend([
        ('dedup-tc',['/benchmark/bin/dedup/dedup-tc','-c','-p','-v','-t',str(a.threads),'-i','/root/800MB.txt','-o','/tmp/output.dat.ddp']),
        ('psearchy-tc',['/bin/sh','-c',f'exec /benchmark/bin/psearchy/pedsort-tc -t /benchmark/test_db/db -c {a.threads} -m 512 < /benchmark/bin/psearchy/linux_files_index'])])
    selected=a.workloads or ['jvm','metis','dedup-pt','psearchy-pt']
    commands=[(name,command) for name,command in commands if name in selected]
    binaries={command[0] if not name.startswith('psearchy-') else
              '/benchmark/bin/psearchy/pedsort'+('-tc' if name.endswith('-tc') else '')
              for name,command in commands}
    binary_sha256={p:digest(p) for p in sorted(binaries)}
    batch_plan = dict(system=a.system,threads=a.threads,
        workload_order=[name for name,_ in commands],pair_order=['off','on'] if a.collector_state == 'pair' else None,
        collector_states=states,purpose=a.purpose,jvm_launches=a.jvm_launches,
        trial_id=a.trial_id,repetition=a.repetition,
        expected_trials=[name+('-on' if state == 'active' else '-off')+
                         (f'-launch{launch:03d}' if name == 'jvm' and launch_limit > 1 else '')
                         for name,_ in commands for state in states
                         for launch in range(1,(launch_limit if name == 'jvm' else 1)+1)],
        input_sha256=inputs,binary_sha256=binary_sha256,
        adaptive_jvm=dict(enabled=adaptive,minimum_samples=a.jvm_min_samples,maximum_launches=launch_limit))
    (a.output/'batch-plan.json').write_text(json.dumps(batch_plan,indent=2)+'\n')
    records=[]
    failures=[]
    actual_trials=[]
    jvm_samples=0
    jvm_completed=0
    for workload,command in commands:
        for state,launch in [(state,launch) for state in states
                             for launch in range(1,(launch_limit if workload == 'jvm' else 1)+1)]:
            if adaptive and workload == 'jvm' and launch > a.jvm_launches and jvm_samples >= a.jvm_min_samples:
                break
            enabled = state == 'active'
            if workload.startswith('psearchy-'):
                shutil.rmtree('/benchmark/test_db',ignore_errors=True)
                for i in range(a.threads):Path(f'/benchmark/test_db/db{i}').mkdir(parents=True,exist_ok=True)
            label=workload+('-on' if enabled else '-off')
            if workload == 'jvm' and launch_limit > 1: label += f'-launch{launch:03d}'
            actual_trials.append(label)
            dest=a.output/label
            print(json.dumps(dict(stage='start',workload=workload,enabled=enabled)),flush=True)
            before=resource.getrusage(resource.RUSAGE_CHILDREN)
            begin=time.monotonic_ns()
            if enabled:
                if a.system=='linux':
                    argv=['python3',str(collector/'collect_linux.py'),'--output',str(dest),'--workload-id',workload,
                          '--frequency',str(a.frequency),'--timeout',str(a.workload_timeout),'--',*command]
                else:argv=['sh',str(collector/'collect_corten.sh'),str(dest),'--',*command]
                rc=subprocess.run(argv).returncode
            else:
                dest.mkdir()
                from collect_linux import run as bounded_run
                rc=bounded_run(command,dest/'workload.stdout',dest/'workload.stderr',a.workload_timeout)
            end=time.monotonic_ns()
            after=resource.getrusage(resource.RUSAGE_CHILDREN)
            record=dict(system=a.system,workload_id=workload,threads=a.threads,enabled=enabled,command=command,
                        allocator='tcmalloc' if workload.endswith('-tc') else ('ptmalloc' if workload.endswith('-pt') else None),
                        collector_state=state,purpose=a.purpose,trial_id=a.trial_id,repetition=a.repetition,
                        launch_index=launch,planned_launch_limit=launch_limit if workload == 'jvm' else 1,
                        independent_unit='VM boot; multiple launches in this boot are not independent trials',
                        baseline_kind=('no perf' if not enabled else 'perf sampling') if a.system=='linux' else
                                      ('feature-disabled kernel' if state == 'disabled' else 'feature-enabled kernel, recorder '+state),
                        input_sha256=inputs,binary_sha256=binary_sha256,exit_status=rc,outer_elapsed_ns=end-begin,
                        outer_children_cpu_seconds=after.ru_utime+after.ru_stime-before.ru_utime-before.ru_stime,
                        definition='whole process; preparation excluded; one JVM launch; not benchmark internal timer',
                        timing_limit='outer enabled duration includes collector setup/export/decoding; do not use as pure instrumentation overhead')
            (dest/'trial.json').write_text(json.dumps(record,indent=2)+'\n')
            records.append(record)
            if workload == 'jvm':
                jvm_completed += 1
                summary_path = dest/'summary.json'
                if adaptive and summary_path.exists():
                    jvm_samples += json.loads(summary_path.read_text())['accounting']['samples']
            print(json.dumps(dict(workload=workload,enabled=enabled,exit_status=rc)),flush=True)
            if rc: failures.append(label)
    batch_plan['expected_trials'] = actual_trials
    batch_plan['adaptive_jvm'].update(completed_launches=jvm_completed,total_samples=jvm_samples if adaptive else None,
        sample_target_met=jvm_samples >= a.jvm_min_samples if adaptive else None,
        insufficient_at_cap=adaptive and jvm_samples < a.jvm_min_samples)
    (a.output/'batch-plan.json').write_text(json.dumps(batch_plan,indent=2)+'\n')
    (a.output/'batch.json').write_text(json.dumps(records,indent=2)+'\n')
    return 2 if failures else 0

if __name__=='__main__':raise SystemExit(main())
