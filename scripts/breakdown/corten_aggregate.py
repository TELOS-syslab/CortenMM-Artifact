#!/usr/bin/env python3
"""Validate bounded online Corten phase totals; never repair invalid residuals."""
import argparse
import json
from pathlib import Path
from account import PHASES, artifact, template


def summarize(raw, metadata):
    rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    heads = [r for r in rows if r.get('type') == 'aggregate_header']
    tasks = [r for r in rows if r.get('type') == 'aggregate_tasks']
    cpus = [r for r in rows if r.get('type') == 'aggregate_cpu']
    if len(heads) != 1 or len(tasks) != 1:
        raise ValueError('exactly one aggregate header/task footer required')
    h, t = heads[0], tasks[0]
    for key in ('scoped_tasks', 'offcpu_ns', 'open_stack_entries'):
        if type(t[key]) is not int or t[key] < 0:
            raise ValueError('invalid task aggregate')
    if type(h['cpu_count']) is not int or h['cpu_count'] < 1 or t['scoped_tasks'] < 1:
        raise ValueError('empty CPU or task scope')
    if h['schema_version'] != 1 or not 0 < h['begin_ns'] <= h['end_ns']:
        raise ValueError('invalid online interval')
    result = template(metadata, 'exact_online')
    result['collector'].update(version=1, clock=h['clock'], enabled=True,
                               complete_hooks=h['complete_hooks'], task_slots=h['task_slots'])
    result['window'] = dict(id=str(h['epoch']), begin_ns=h['begin_ns'], end_ns=h['end_ns'],
                           definition='whole child command with collector-shell start/wait/stop overhead',
                           benchmark_internal_region=False)
    result['scope'] = dict(kind='task_descendants', root_tid=h['root_tid'],
                           cpu_ids=list(range(h['cpu_count'])), included_task_count=t['scoped_tasks'])
    errors = result['invalid_reasons']
    if len(rows) != len(cpus) + 2:
        errors.append('unknown aggregate records')
    if len(cpus) != h['cpu_count'] or {c['cpu'] for c in cpus} != set(range(h['cpu_count'])):
        errors.append('missing or duplicate CPU totals')
    if not h['complete_hooks'] or not h['start_rendezvous_complete']:
        errors.append('incomplete hooks or CPU start rendezvous')
    for c in cpus:
        for key in ('exclusive', 'inclusive', 'entries', 'failures'):
            if len(c[key]) != len(PHASES) or any(type(n) is not int or n < 0 for n in c[key]):
                raise ValueError('invalid phase vector')
        for key in ('idle_ns', 'unrelated_ns', 'unscoped_irq_ns', 'invalid', 'events'):
            if type(c[key]) is not int or c[key] < 0:
                raise ValueError('invalid CPU counter')
        if c['invalid']:
            errors.append(f"CPU {c['cpu']} collector state/capacity errors: {c['invalid']}")
        if sum(c['exclusive']) + c['idle_ns'] + c['unrelated_ns'] != h['end_ns'] - h['begin_ns']:
            errors.append(f"CPU {c['cpu']} capacity invariant failed")
        if any(i < e for i, e in zip(c['inclusive'], c['exclusive'])):
            errors.append(f"CPU {c['cpu']} inclusive invariant failed")
    totals = {key: [sum(c[key][i] for c in cpus) for i in range(len(PHASES))]
              for key in ('exclusive', 'inclusive', 'entries', 'failures')}
    active = sum(totals['exclusive'])
    result['phases'] = [dict(id=p, exclusive_cpu_ns=totals['exclusive'][i],
        inclusive_cpu_ns=totals['inclusive'][i], entries=totals['entries'][i],
        errors=totals['failures'][i], sample_count=None, sample_weight=None,
        fraction_active_cpu=totals['exclusive'][i] / active if active else None)
        for i, p in enumerate(PHASES)]
    result['accounting'] = dict(active_cpu_ns=active,
        idle_cpu_ns=sum(c['idle_ns'] for c in cpus),
        unrelated_cpu_ns=sum(c['unrelated_ns'] for c in cpus),
        unscoped_interrupt_cpu_ns=sum(c['unscoped_irq_ns'] for c in cpus),
        capacity_cpu_ns=(h['end_ns'] - h['begin_ns']) * h['cpu_count'],
        offcpu_ns=t['offcpu_ns'], transitions=sum(c['events'] for c in cpus),
        collector_errors=sum(c['invalid'] for c in cpus), unknown_cpu_ns=totals['exclusive'][-1],
        lost_events=0, invariant_error_ns=0)
    result['boundary'] = dict(open_stack_entries=t['open_stack_entries'])
    result['validity'] = 'invalid' if errors else 'valid'
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('raw', type=Path)
    ap.add_argument('--metadata', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    a = ap.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    dest = a.output / 'aggregate.raw.jsonl'
    dest.write_bytes(a.raw.read_bytes())
    result = summarize(dest.read_text(), json.loads(a.metadata.read_text()))
    result['raw_artifacts'] = [artifact(dest, 'jsonl'), artifact(a.metadata, 'json')]
    result['parser_sources'] = [artifact(Path(__file__).resolve(), 'python')]
    (a.output / 'summary.json').write_text(json.dumps(result, indent=2) + '\n')
    return 0 if result['validity'] == 'valid' else 2


if __name__ == '__main__':
    raise SystemExit(main())
