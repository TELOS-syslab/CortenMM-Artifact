#!/usr/bin/env python3
"""Normalize stopped Corten JSONL, preserve raw trace, and account observed window."""
import argparse
import json
from pathlib import Path
from account import account, artifact


def normalize(raw, metadata):
    lines = raw.splitlines()
    if '__CORTEN_BREAKDOWN_BEGIN__' in lines:
        begin = lines.index('__CORTEN_BREAKDOWN_BEGIN__') + 1
        try:
            lines = lines[begin:lines.index('__CORTEN_BREAKDOWN_END__', begin)]
        except ValueError as exc:
            raise ValueError('serial export missing end marker') from exc
    records = [json.loads(line) for line in lines if line.strip()]
    headers = [r for r in records if r.get('type') == 'header']
    if len(headers) != 1:
        raise ValueError('expected exactly one stopped epoch header')
    h = headers[0]
    if h['schema_version'] != 1 or not h['end_ns'] or h['end_ns'] < h['begin_ns']:
        raise ValueError('invalid or active epoch')
    cpu_starts = [r for r in records if r.get('type') == 'cpu_start']
    cpu_ends = [r for r in records if r.get('type') == 'cpu_end']
    # Charge a common interval only after every CPU has its first observed state.
    # Replay the captured prefix to reconstruct nesting/task membership at that boundary.
    begin = max([h['begin_ns']] + [r['ts_ns'] for r in cpu_starts])
    meta = dict(metadata, schema_version=1, system=metadata.get('system', 'corten'),
                collector=dict(kind='exact_events', version=1, clock=h['clock'],
                               enabled=True, complete_hooks=h['complete_hooks'], epoch=h['epoch']),
                window=dict(id=str(h['epoch']), definition='common observed subwindow of whole command shell and task descendants',
                            begin_ns=begin, end_ns=h['end_ns'], capture_begin_ns=h['begin_ns'],
                            start_clipped_ns=begin-h['begin_ns'], benchmark_internal_region=False),
                scope=dict(kind='task_descendants', root_tid=h['root_tid'], cpu_ids=list(range(h['cpu_count']))),
                initial_tasks=[dict(tid=h['root_tid'], base='other_kernel')])
    events = []
    if not h.get('start_rendezvous_complete', True):
        events.append(dict(event='invalid', ts_ns=h['end_ns'], reason='initial CPU rendezvous timed out'))
    for r in records:
        kind = r.get('type')
        if kind == 'cpu_start':
            events.append(dict(event='snapshot', ts_ns=r['ts_ns'], cpu=r['cpu'], tid=r['tid'] or None,
                               irq_depth=r['irq_depth']))
        elif kind == 'event':
            e = dict(r)
            e.pop('type')
            if e['event'] == 'switch':
                e.update(prev_tid=e['tid'] or None, next_tid=e.pop('other_tid') or None)
            elif e['event'] == 'fork':
                e['child_tid'] = e.pop('other_tid')
            if e['ts_ns'] <= h['end_ns']:
                events.append(e)
        elif kind == 'cpu_end':
            if r['lost']:
                events.append(dict(event='lost', ts_ns=h['end_ns'], cpu=r['cpu'], count=r['lost']))
        elif kind != 'header':
            raise ValueError('unknown raw record type')
    # Stable sorting retains cpu_start before its first transition at the same timestamp.
    events.sort(key=lambda e: e['ts_ns'])
    expected = set(range(h['cpu_count']))
    for name, rows in [('initial states', cpu_starts), ('stop acknowledgements', cpu_ends)]:
        if {r['cpu'] for r in rows} != expected or len(rows) != len(expected):
            events.append(dict(event='invalid', ts_ns=h['end_ns'], reason='missing or duplicate ' + name))
    for c in cpu_ends:
        observed = sum(1 for r in records if r.get('type') == 'event' and r['cpu'] == c['cpu'])
        if observed != c['events']:
            events.append(dict(event='invalid', ts_ns=h['end_ns'], reason='truncated CPU event stream'))
    return meta, events


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('raw', type=Path)
    ap.add_argument('--metadata', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    a = ap.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    (a.output / 'events.raw.jsonl').write_bytes(a.raw.read_bytes())
    meta, events = normalize(a.raw.read_text(), json.loads(a.metadata.read_text()))
    (a.output / 'metadata.json').write_text(json.dumps(meta, indent=2) + '\n')
    (a.output / 'events.jsonl').write_text(''.join(json.dumps(e) + '\n' for e in events))
    result = account(meta, events)
    result['parser_sources'] = [artifact(Path(__file__).resolve(), 'python'),
                                artifact(Path(__file__).resolve().with_name('account.py'), 'python')]
    result['raw_artifacts'] = [artifact(p, 'jsonl' if p.suffix == '.jsonl' else 'json')
                               for p in sorted(a.output.iterdir())]
    (a.output / 'summary.json').write_text(json.dumps(result, indent=2) + '\n')
    return 0 if result['validity'] == 'valid' else 2


if __name__ == '__main__':
    raise SystemExit(main())
