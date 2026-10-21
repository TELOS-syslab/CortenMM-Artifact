#!/usr/bin/env python3
"""Strict, dependency-free CPU accounting for normalized v1 event streams."""
import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

PHASES = ('user', 'mmap', 'page_fault', 'munmap', 'madvise', 'mprotect',
          'scheduler', 'interrupt', 'other_kernel', 'unknown')


def artifact(path, fmt):
    p = Path(path)
    return {'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest(), 'format': fmt}


def template(meta, kind):
    result = dict(meta)
    result.update(schema_version=1, collector=dict(meta.get('collector', {}), kind=kind),
                  phases=[], accounting={}, invalid_reasons=[], validity='invalid',
                  overhead=meta.get('overhead', {'paired_uninstrumented_run_ids': [],
                                                'elapsed_ratio': None, 'confidence_interval': None}))
    return result


def account(meta, records):
    """Events must be merged in global ns order; equal times retain producer order.

    A window includes an initial task/CPU snapshot. tids are epoch-unique opaque
    identities, not reusable OS pid numbers. None means an idle CPU; unknown
    initial CPUs must be explicitly marked unknown, never inferred idle.
    """
    out = template(meta, 'exact_events')
    reasons = out['invalid_reasons']
    begin, end = meta['window']['begin_ns'], meta['window']['end_ns']
    if not isinstance(begin, int) or not isinstance(end, int) or end < begin:
        raise ValueError('invalid ns window')
    scope = set(meta['scope'].get('included_tids', [meta['scope']['root_tid']]))
    states = {}
    for t in meta.get('initial_tasks', []):
        states[t['tid']] = {'stack': list(t.get('stack', [])), 'base': t.get('base', 'unknown'),
                            'alive': True, 'born': begin, 'starts': [None] * len(t.get('stack', []))}
    cpus = {c: {'tid': None, 'known': False, 'irq': 0} for c in meta['scope']['cpu_ids']}
    for c in meta.get('initial_cpus', []):
        cpus[c['cpu']] = {'tid': c.get('tid'), 'known': True, 'irq': c.get('irq_depth', 0)}
    ex, inc, entries, errors = Counter(), Counter(), Counter(), Counter()
    latency_count, latency_total, latency_max = Counter(), Counter(), Counter()
    counts = Counter(active_cpu_ns=0, idle_cpu_ns=0, unrelated_cpu_ns=0, unknown_capacity_ns=0,
                     offcpu_ns=0, lost_events=0, stack_overflows=0, unmatched_events=0,
                     negative_intervals=0, invariant_error_ns=0)
    capture_begin = meta['window'].get('capture_begin_ns', begin)
    last = capture_begin
    seqs = {}

    def bad(reason):
        if reason not in reasons:
            reasons.append(reason)

    def task(tid):
        if tid not in states:
            states[tid] = {'stack': [], 'base': 'unknown', 'alive': True, 'born': last, 'starts': []}
        return states[tid]

    def charge(now):
        nonlocal last
        dt = now - last
        if dt < 0:
            counts['negative_intervals'] += 1
            bad('nonmonotonic event timestamps')
            return
        dt = max(0, now - max(last, begin))
        running = set()
        for c in cpus.values():
            tid = c['tid']
            if not c['known']:
                counts['unknown_capacity_ns'] += dt
                continue
            if tid is None:
                if c['irq']:
                    counts['unrelated_cpu_ns'] += dt
                    counts['unscoped_interrupt_cpu_ns'] += dt
                else:
                    counts['idle_cpu_ns'] += dt
                continue
            if tid in running and dt:
                bad('task executing on multiple CPUs')
            running.add(tid)
            if tid not in scope:
                counts['unrelated_cpu_ns'] += dt
                if c['irq']:
                    counts['unscoped_interrupt_cpu_ns'] += dt
                continue
            t = task(tid)
            p = 'interrupt' if c['irq'] else (t['stack'][-1] if t['stack'] else t['base'])
            if p not in PHASES:
                bad('unrecognized phase')
                p = 'unknown'
            ex[p] += dt
            counts['active_cpu_ns'] += dt
            # Inclusive totals are diagnostic; repeated recursion counts once per category.
            for phase in set(t['stack'] + [p]):
                if phase in PHASES:
                    inc[phase] += dt
        for tid in scope:
            if tid in states and states[tid]['alive'] and tid not in running:
                counts['offcpu_ns'] += dt
        last = now

    for i, e in enumerate(records):
        try:
            ts, kind = e['ts_ns'], e['event']
            if not isinstance(ts, int):
                raise ValueError('timestamp must be integer ns')
            if ts < capture_begin or ts > end:
                bad('event outside window')
                continue
            charge(ts)
            cpu = e.get('cpu')
            if cpu is not None and cpu not in cpus:
                bad('CPU missing from declared capacity')
                continue
            if 'seq' in e:
                previous = seqs.get(cpu)
                if previous is not None and e['seq'] != previous + 1:
                    bad('per-CPU sequence gap')
                seqs[cpu] = e['seq']
            if kind == 'snapshot':
                cpus[cpu].update(tid=e.get('tid'), known=True, irq=e.get('irq_depth', 0))
                if e.get('tid') is not None:
                    task(e['tid'])
            elif kind == 'fork':
                tid = e['child_tid']
                if tid in states:
                    bad('reused task identity')
                task(tid)
                if e['tid'] in scope:
                    scope.add(tid)
                # A child begins in kernel context; it does not inherit parent's call stack.
                states[tid]['base'] = e.get('base', 'other_kernel')
            elif kind == 'switch':
                c = cpus[cpu]
                if c['known'] and c['tid'] != e['prev_tid']:
                    bad('scheduler previous task mismatch')
                if c['irq']:
                    bad('context switch inside IRQ')
                c.update(tid=e['next_tid'], known=True)
                if e['next_tid'] is not None:
                    task(e['next_tid'])
            elif kind in ('irq_enter', 'irq_exit'):
                c = cpus[cpu]
                c['irq'] += 1 if kind == 'irq_enter' else -1
                if c['irq'] < 0:
                    counts['unmatched_events'] += 1
                    bad('unmatched IRQ exit')
                    c['irq'] = 0
            elif kind in ('enter', 'exit', 'mode', 'task_exit'):
                tid = e['tid']
                t = task(tid)
                if cpu is not None and (not cpus[cpu]['known'] or cpus[cpu]['tid'] != tid):
                    bad('task event without matching scheduler state')
                if kind == 'mode':
                    if e['phase'] not in ('user', 'other_kernel', 'unknown'):
                        raise ValueError('invalid mode')
                    t['base'] = e['phase']
                elif kind == 'enter':
                    p = e['phase']
                    if p not in PHASES:
                        raise ValueError('invalid phase')
                    t['stack'].append(p)
                    t['starts'].append(ts)
                    if tid in scope and ts >= begin:
                        entries[p] += 1
                    if len(t['stack']) > meta.get('max_depth', 64):
                        counts['stack_overflows'] += 1
                        bad('phase stack overflow')
                elif kind == 'exit':
                    if not t['stack'] or t['stack'][-1] != e['phase']:
                        counts['unmatched_events'] += 1
                        bad('unmatched phase exit')
                    else:
                        t['stack'].pop()
                        start = t['starts'].pop()
                        if start is not None and start >= begin and tid in scope:
                            p = e['phase']
                            latency_count[p] += 1
                            latency_total[p] += ts - start
                            latency_max[p] = max(latency_max[p], ts - start)
                    if e.get('error') and tid in scope and ts >= begin:
                        errors[e['phase']] += 1
                else:
                    if t['stack']:
                        bad('task exited with live phase stack')
                    t['alive'] = False
            elif kind == 'lost':
                counts['lost_events'] += e['count']
                bad('lost events')
            elif kind == 'invalid':
                bad(e.get('reason', 'collector invalidity'))
            elif kind != 'marker':
                raise ValueError('unknown event kind')
        except (KeyError, TypeError, ValueError) as exc:
            bad(f'malformed event {i}: {exc}')
    charge(end)
    # Live stacks at stop are permitted: explicitly clipped, not implicitly closed.
    out['boundary'] = {'open_stacks': {str(tid): t['stack'] for tid, t in states.items()
                                      if tid in scope and t['alive'] and t['stack']},
                       'retired_stacks': {str(tid): t['stack'] for tid, t in states.items()
                                          if tid in scope and not t['alive'] and t['stack']},
                       'irq_depths': {str(c): s['irq'] for c, s in cpus.items() if s['irq']}}
    counts['unknown_cpu_ns'] = ex['unknown']
    counts['capacity_cpu_ns'] = (end - begin) * len(cpus)
    counts['invariant_error_ns'] = sum(ex.values()) - counts['active_cpu_ns']
    counts['capacity_error_ns'] = (counts['active_cpu_ns'] + counts['idle_cpu_ns'] +
                                  counts['unrelated_cpu_ns'] + counts['unknown_capacity_ns'] -
                                  counts['capacity_cpu_ns'])
    if counts['invariant_error_ns'] or counts['capacity_error_ns']:
        bad('CPU accounting invariant failed')
    if counts['unknown_capacity_ns']:
        bad('missing initial CPU state')
    if not meta.get('collector', {}).get('complete_hooks', False):
        bad('collector does not attest complete hooks')
    out['operation_latency'] = [dict(id=p, completed_in_window=latency_count[p],
                                     total_wall_ns=latency_total[p], max_wall_ns=latency_max[p])
                                for p in PHASES]
    out['scope'] = dict(meta['scope'], included_tids=sorted(scope))
    out['accounting'] = dict(counts)
    out['phases'] = [dict(id=p, exclusive_cpu_ns=ex[p], inclusive_cpu_ns=inc[p],
                          entries=entries[p], errors=errors[p], sample_count=None, sample_weight=None,
                          fraction_active_cpu=ex[p] / counts['active_cpu_ns'] if counts['active_cpu_ns'] else None)
                     for p in PHASES]
    out['validity'] = 'valid' if not reasons else 'invalid'
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('metadata', type=Path)
    ap.add_argument('events', type=Path)
    ap.add_argument('--output', required=True, type=Path)
    args = ap.parse_args()
    meta = json.loads(args.metadata.read_text())
    events = []
    for number, line in enumerate(args.events.read_text().splitlines(), 1):
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            events.append({'event': 'invalid', 'ts_ns': meta['window']['begin_ns'],
                           'reason': f'malformed JSON line {number}'})
    out = account(meta, events)
    out['raw_artifacts'] = [artifact(args.metadata, 'json'), artifact(args.events, 'jsonl')]
    args.output.write_text(json.dumps(out, indent=2) + '\n')
    return 0 if out['validity'] == 'valid' else 2


if __name__ == '__main__':
    raise SystemExit(main())
