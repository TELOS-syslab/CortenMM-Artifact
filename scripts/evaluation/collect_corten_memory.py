#!/usr/bin/env python3
"""Collect accepted Corten diagnostic PT/requested/slot bytes at parked barriers.

Separate from the frozen migration collector. This prospective collector needs
a native gate before use in a paper matrix; no kernel/source change is needed.
"""
import argparse
import hashlib
import json
from pathlib import Path
import selectors
import signal
import subprocess
import time

from collect_memory import observe

LAYOUT_QUALIFICATION = ('Diagnostic memory_accounting NodeState<C> layout, including inline PerPtMeta IntervalSet '
                        'allocator/accounting Arc handles; requested and charged slots are measured separately. '
                        'Rooted PT plus selected structural auxiliary storage for64MiB mapped+populated synthetic '
                        'workload; not production-layout, total heap, global slab or1.6GB Metis memory.')

BYTE_FIELDS = ('CortenPtBytes', 'CortenNodeRequested', 'CortenNodeCharged',
               'CortenAuxRequested', 'CortenAuxCharged')
COUNT_FIELDS = ('CortenPtPages', 'CortenAuxAllocations')


def stat_identity(text):
    fields = text.rsplit(') ', 1)[1].split()
    return {'state': fields[0], 'start_ticks': int(fields[19])}


def parked(pid, workers, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tasks, raw_stats = {}, {}
        for path in sorted((Path('/proc') / str(pid) / 'task').iterdir()):
            if path.name.isdigit():
                raw_stats[path.name] = (path / 'stat').read_text()
                tasks[path.name] = stat_identity(raw_stats[path.name])
        if len(tasks) == workers + 1 and str(pid) in tasks and all(row['state'] == 'S' for row in tasks.values()):
            return tasks, raw_stats
        time.sleep(.001)
    raise TimeoutError('Expected main + every worker sleeping at the held phase')


def metadata(observation):
    values, counts = observation.get('status_bytes', {}), observation.get('status_counts', {})
    if not all(key in values for key in BYTE_FIELDS) or not all(key in counts for key in COUNT_FIELDS):
        raise ValueError('Missing actual memory_accounting feature fields')
    selected = {key: values[key] for key in BYTE_FIELDS} | {key: counts[key] for key in COUNT_FIELDS}
    if any(type(value) is not int or value < 0 for value in selected.values()) or selected['CortenPtPages'] < 1:
        raise ValueError('Invalid negative/noninteger counters or empty process root PT')
    if selected['CortenPtBytes'] != 4096 * selected['CortenPtPages']:
        raise ValueError('PT page/byte counts disagree')
    if selected['CortenNodeCharged'] < selected['CortenNodeRequested'] or selected['CortenAuxCharged'] < selected['CortenAuxRequested']:
        raise ValueError('Slot charge is smaller than requested bytes')
    return selected


def totals(selected):
    return {'pt_bytes': selected['CortenPtBytes'],
            'aux_requested_bytes': selected['CortenNodeRequested'] + selected['CortenAuxRequested'],
            'aux_slot_bytes': selected['CortenNodeCharged'] + selected['CortenAuxCharged'],
            'rooted_requested_bytes': selected['CortenPtBytes'] + selected['CortenNodeRequested'] + selected['CortenAuxRequested'],
            'rooted_slot_bytes': selected['CortenPtBytes'] + selected['CortenNodeCharged'] + selected['CortenAuxCharged']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--probe', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--system', choices=('adv', 'rw'), required=True)
    parser.add_argument('--threads', type=int, required=True)
    parser.add_argument('--bytes', type=int, default=64*1024*1024)
    parser.add_argument('--layout', choices=('contiguous-balanced', 'contiguous-floor'), default='contiguous-balanced')
    parser.add_argument('--timeout', type=float, default=120)
    args = parser.parse_args()
    if not 1 <= args.threads <= 384 or args.bytes < 4096 or args.bytes % 4096 or args.timeout <= 0:
        parser.error('Invalid worker count/bytes/deadline')
    args.output.mkdir(parents=True, exist_ok=False)
    command = [str(args.probe.resolve()), str(args.threads), str(args.bytes), args.layout, 'distinct']
    record = {'schema_version': 1, 'kind': 'accepted_corten_parked_memory', 'status': 'failed',
              'paper_eligible': False, 'system': args.system, 'threads': args.threads, 'mapped_bytes': args.bytes,
              'layout': args.layout, 'command': command, 'probe_sha256': hashlib.sha256(args.probe.read_bytes()).hexdigest(),
              'replication_unit': 'one process in this fresh guest; host ledger must prove independent boots',
              'phase_scope': 'BASELINE before mmap after worker startup; READY after mapping + population',
              'accounting_layout_qualification': LAYOUT_QUALIFICATION,
              'observations': {}, 'parked_tasks': {}}
    pages = args.bytes // 4096
    record['touched_bytes'] = (pages // args.threads * args.threads if args.layout == 'contiguous-floor' else pages) * 4096
    process = None
    previous_signals = {}

    def interrupted(signum, frame):
        raise RuntimeError('interrupted by signal ' + str(signum))

    for signum in (signal.SIGTERM, signal.SIGINT):
        previous_signals[signum] = signal.signal(signum, interrupted)
    try:
        with (args.output / 'stderr').open('xb') as stderr:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr)
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                for phase in ('BASELINE', 'READY'):
                    if not selector.select(args.timeout):
                        raise TimeoutError('Missing ' + phase)
                    line = process.stdout.readline().decode().strip()
                    if line != f'{phase} {process.pid}':
                        raise ValueError('Wrong phase/PID marker: ' + line)
                    before, before_raw = parked(process.pid, args.threads, args.timeout)
                    snapshots = [observe(process.pid, args.output, phase.lower() + f'-{index}') for index in range(3)]
                    counters = [metadata(snapshot) for snapshot in snapshots]
                    after, after_raw = parked(process.pid, args.threads, args.timeout)
                    for moment, raw_stats in [('before', before_raw), ('after', after_raw)]:
                        for tid, raw_stat in raw_stats.items():
                            (args.output / f'{phase.lower()}-{moment}-tid{tid}-stat.txt').write_text(raw_stat)
                    if before != after or any(values != counters[0] for values in counters):
                        raise ValueError('Parked identity/metadata changed')
                    record['observations'][phase] = snapshots
                    record['parked_tasks'][phase] = before
                    record.setdefault('component_bytes', {})[phase] = totals(counters[0])
                    process.stdin.write(b'x'); process.stdin.flush()
                process.stdin.close()
                process.wait(timeout=args.timeout)
                tail = process.stdout.read().decode()
                (args.output / 'probe-tail.txt').write_text(tail)
                if process.returncode != 0 or tail.strip() != 'MEMORY_PROBE_PASS':
                    raise ValueError('Probe did not finish normally')
        if record['parked_tasks']['BASELINE'] != record['parked_tasks']['READY']:
            raise ValueError('Process/TID identity changed between phases')
        before, after = (record['observations'][phase][0]['status_bytes'] for phase in ('BASELINE', 'READY'))
        if after.get('VmSize', 0) - before.get('VmSize', 0) != args.bytes:
            raise ValueError('VmSize increment differs from the explicit mapping')
        record['delta_status_bytes'] = {key: value - before[key] for key, value in after.items() if key in before}
        before_total, after_total = (record['component_bytes'][phase] for phase in ('BASELINE', 'READY'))
        record['delta_component_bytes'] = {key: after_total[key] - before_total[key] for key in after_total}
        record['status'] = 'passed'
    except Exception as error:
        record['error'] = str(error)
    finally:
        if process and process.poll() is None:
            process.kill(); process.wait()
        for signum, handler in previous_signals.items():
            signal.signal(signum, handler)
        record['native_exit'] = process.returncode if process else None
        record['raw_bindings'] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                  for path in args.output.iterdir() if path.is_file() and path.name != 'summary.json'}
        record['exclusions'] = ['heap referents of diagnostic tracker Arcs beyond counted NodeState; inline Arc handles included',
                                'VA allocator state', 'external file/VMO backing/reverse maps',
                                'global frame metadata', 'slab backing/reserves/fragmentation', 'detached retirement']
        (args.output / 'summary.json').write_text(json.dumps(record, indent=2) + '\n')
    return int(record['status'] != 'passed')


if __name__ == '__main__':
    raise SystemExit(main())
