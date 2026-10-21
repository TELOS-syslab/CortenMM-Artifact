#!/usr/bin/env python3
"""Capture MM proc observations at explicit before/after faulting barriers."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import selectors
import subprocess
import time


def observe(pid, destination, name):
    observation = {'monotonic_ns': time.monotonic_ns(), 'pid': pid, 'status_bytes': {}}
    for leaf in ('status', 'maps', 'smaps_rollup'):
        try:
            raw = (Path('/proc') / str(pid) / leaf).read_bytes()
            (destination / (name + '-' + leaf + '.txt')).write_bytes(raw)
            if leaf in ('status', 'smaps_rollup'):
                fields_key = leaf + '_bytes'
                observation.setdefault(fields_key, {})
                for line in raw.decode().splitlines():
                    key, _, value = line.partition(':')
                    fields = value.split()
                    if len(fields) == 2 and fields[1] in ('kB', 'B'):
                        observation[fields_key][key] = int(fields[0]) * (1024 if fields[1] == 'kB' else 1)
                    elif leaf == 'status' and key.startswith('Corten') and len(fields) == 1:
                        observation.setdefault('status_counts', {})[key] = int(fields[0])
            else:
                observation['mapping_lines'] = len(raw.splitlines())
        except OSError as error:
            observation[leaf + '_error'] = str(error)
    return observation


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--probe', type=Path, required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--threads', type=int, required=True)
    ap.add_argument('--system-label', default='unspecified')
    ap.add_argument('--boot-run-id', help='Runner invocation identifying the shared guest boot')
    ap.add_argument('--bytes', type=int, default=64 * 1024 * 1024)
    ap.add_argument('--layout', choices=('contiguous-balanced', 'contiguous-floor', 'strided'), default='contiguous-balanced')
    ap.add_argument('--affinity', choices=('distinct', 'none'), default='distinct')
    ap.add_argument('--timeout', type=float, default=120)
    ap.add_argument('--snapshot-repeats', type=int, default=2, help='Repeat parked observations to detect observer-induced metadata growth')
    args = ap.parse_args()
    if not 1 <= args.threads <= 384 or args.bytes <= 0 or args.bytes % 4096 or args.timeout <= 0 or args.snapshot_repeats < 1:
        ap.error('Valid thread count, page-aligned positive bytes and positive timeout required')
    args.output.mkdir(parents=True, exist_ok=False)
    command = [str(args.probe.resolve()), str(args.threads), str(args.bytes), args.layout, args.affinity]
    pages = args.bytes // 4096
    touched_pages = pages // args.threads * args.threads if args.layout == 'contiguous-floor' else pages
    record = {'schema_version': 2, 'kind': 'synthetic_mapping_metadata_barrier',
              'system': platform.uname()._asdict(), 'command': command,
              'system_label': args.system_label,
              'boot_run_id': args.boot_run_id, 'replication_unit': 'process execution within a guest boot',
              'probe_sha256': hashlib.sha256(args.probe.read_bytes()).hexdigest(),
              'threads': args.threads, 'mapped_bytes': args.bytes,
              'layout': args.layout, 'affinity_policy': args.affinity,
              'remainder_policy': 'leave_tail_unfaulted' if args.layout == 'contiguous-floor' else 'cover_all_pages',
              'touched_pages': touched_pages, 'touched_bytes': touched_pages * 4096,
              'untouched_tail_pages': pages - touched_pages,
              'total_mm_metadata_bytes': None, 'total_mm_metadata_fraction': None,
              'metadata_scope': 'VmPTE delta only; total PT plus auxiliary allocation unsupported',
              'observations': {}, 'status': 'error'}
    record['snapshot_repeats'] = args.snapshot_repeats
    record['snapshot_stability'] = {}
    proc = None
    try:
        with (args.output / 'stderr').open('wb') as err:
            proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                for phase in ('BASELINE', 'READY'):
                    if not selector.select(args.timeout):
                        raise TimeoutError('Waiting for ' + phase)
                    line = proc.stdout.readline().decode().strip()
                    if line != f'{phase} {proc.pid}':
                        raise RuntimeError('Unexpected probe response: ' + line)
                    record['observations'][phase.lower()] = observe(proc.pid, args.output, phase.lower())
                    repeated = [record['observations'][phase.lower()]]
                    for index in range(1, args.snapshot_repeats):
                        repeated.append(observe(proc.pid, args.output, f'{phase.lower()}-repeat{index + 1}'))
                    record['observations'][phase.lower() + '_repeated'] = repeated
                    signatures = [{key: value for key, value in item.get('status_bytes', {}).items() if key.startswith('Corten')}
                                  | item.get('status_counts', {}) for item in repeated]
                    stable = all(signature == signatures[0] for signature in signatures) if signatures[0] and len(signatures) > 1 else None
                    record['snapshot_stability'][phase.lower()] = stable
                    if stable is False:
                        raise RuntimeError('Parked Corten metadata changed during repeated ' + phase + ' observations')
                    proc.stdin.write(b'x')
                    proc.stdin.flush()
                proc.stdin.close()
                proc.wait(timeout=args.timeout)
                remainder = proc.stdout.read().decode()
                if proc.returncode or 'MEMORY_PROBE_PASS' not in remainder:
                    raise RuntimeError('Probe failed: ' + remainder)
            before = record['observations']['baseline']['status_bytes']
            after = record['observations']['ready']['status_bytes']
            record['delta_status_bytes'] = {key: value - before[key] for key, value in after.items() if key in before}
            before_counts = record['observations']['baseline'].get('status_counts', {})
            after_counts = record['observations']['ready'].get('status_counts', {})
            record['delta_status_counts'] = {key: value - before_counts[key] for key, value in after_counts.items() if key in before_counts}
            delta = record['delta_status_bytes'].get('VmPTE')
            record['page_table_fraction_of_mapping'] = delta / args.bytes if delta is not None else None
            accounted_fields = ('CortenPtBytes', 'CortenNodeCharged', 'CortenAuxCharged')
            record['live_tree_accounted_phase_bytes'] = {
                phase: sum(fields[key] for key in accounted_fields) if all(key in fields for key in accounted_fields) else None
                for phase, fields in (('baseline', before), ('ready', after))}
            if all(key in record['delta_status_bytes'] for key in accounted_fields):
                record['live_tree_accounted_delta_bytes'] = sum(record['delta_status_bytes'][key] for key in accounted_fields)
                record['live_tree_accounted_delta_fraction'] = record['live_tree_accounted_delta_bytes'] / args.bytes
            else:
                record['live_tree_accounted_delta_bytes'] = None
                record['live_tree_accounted_delta_fraction'] = None
            before_exact = record['observations']['baseline'].get('smaps_rollup_bytes', {})
            after_exact = record['observations']['ready'].get('smaps_rollup_bytes', {})
            record['delta_smaps_rollup_bytes'] = {key: value - before_exact[key] for key, value in after_exact.items() if key in before_exact}
            record['status'] = 'passed'
    except Exception as error:
        record['error'] = str(error)
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait()
    record['limitations'] = ['Synthetic anonymous mapping, not the 1.6GB Metis workload.',
                             'Workers have started and completed affinity setup before baseline; stacks remain alive at both barriers.',
                             'contiguous-floor preserves historical page assignment without the historical unsafe latency array.',
                             'Mapping address, worker startup and observation protocol differ from the historical producer.',
                             'VmPTE, when available, excludes VMA and auxiliary heap metadata.',
                             'Corten diagnostic subtotal covers rooted user PT pages, actual boxed NodeState slots and live BTree allocation slots.',
                             'Corten diagnostic tracker Arcs, global frame metadata, slab fragmentation/reserves, per-CPU VA state, reverse maps and detached retirement are excluded; subtotal is not total MM overhead.',
                             'The diagnostic allocator handle may enlarge NodeState; actual diagnostic layout is charged without silently substituting production sizes.',
                             'Linux status RSS counters may lag; smaps_rollup is separately retained when available.',
                             'No total-MM-memory overhead is inferred from missing metadata fields.']
    worker_line = next((line for line in (args.output / 'stderr').read_text().splitlines() if line.startswith('WORKER_CPUS ')), None)
    record['worker_guest_cpus'] = [int(cpu) for cpu in worker_line.split()[1:]] if worker_line else None
    advice_line = next((line for line in (args.output / 'stderr').read_text().splitlines() if line.startswith('NOHUGEPAGE_ADVICE_ERRNO ')), None)
    record['nohugepage_advice_errno'] = int(advice_line.split()[1]) if advice_line else None
    record['limitations'].append('MADV_NOHUGEPAGE requested for the data mapping; errno and AnonHugePages reveal support/actual huge-page use.')
    (args.output / 'summary.json').write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps({'status': record['status'], 'output': str(args.output),
                      'delta_status_bytes': record.get('delta_status_bytes'), 'error': record.get('error')}))
    return int(record['status'] != 'passed')


if __name__ == '__main__':
    raise SystemExit(main())
