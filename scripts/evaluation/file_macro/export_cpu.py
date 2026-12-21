"""Recompute whole-command CPU weights and tracing overhead from separate boots."""
import argparse
import csv
import json
from pathlib import Path
import re
import sys

from export import WIDTHS, check, observations, single

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'breakdown'))
import corten_aggregate
import perf_samples
from account import PHASES


def phase_data(folder, system, workload, workers, *, scale=False):
    cpus = workers if scale else 32
    reads = 15360 if scale else 16384
    data = json.loads((folder / 'window.json').read_text())
    argv = json.loads((folder / 'argv.json').read_text())
    err = (folder / 'command.err').read_text(errors='replace')
    linux = system == 'linux'
    window = data['window']
    check(0 < window['begin_ns'] < window['end_ns'], folder)
    check(window['exit_status'] in ((0, -15, 143) if workload == 'apache' else (0,)), folder)
    check('/app/wrk' not in argv and '/app/mapping.so' not in ' '.join(argv), folder)
    if workload == 'apache':
        check('/app/apache2' in argv and '/app/local.so' in argv, folder)
    else:
        check('/app/db_bench' in argv and f'--threads={workers}' in argv and
              f'--reads={reads//workers}' in argv and '--open_files=64' in argv, folder)
    check(not re.search(r'panic|corruption|error:|failed|segmentation fault', err, re.I), folder)
    if linux:
        check(argv[:12] == ['perf', 'record', '--sample-cpu', '--clockid', 'mono', '-e',
                            'cpu-clock', '-F', '199', '-g', '-o', '/tmp/file.perf'], folder)
        check((folder / 'perf.data').stat().st_size > 0 and not (folder / 'script.err').stat().st_size, folder)
        check('Captured and wrote' in err and not re.search(r'lost|throttl|warning', err, re.I), folder)
        result, samples = perf_samples.summarize(data, (folder / 'perf-script.txt').read_text(), data['max_stack'])
        check(result['validity'] == 'valid', (folder, result['invalid_reasons'][:2]))
        check(samples and all(s['cpu'] in range(cpus) and s['period'] > 0 for s in samples), folder)
        # Presence in a partial stack does not change the primary classification.
        def contains(sample, name):
            return any(symbol == name and dso == '[kernel.kallsyms]' for symbol, dso in sample['frames'])
        def mapping_path(sample):
            return any(dso == '[kernel.kallsyms]' and symbol in (
                'ksys_mmap_pgoff', '__x64_sys_mmap', 'vm_mmap_pgoff', '__x64_sys_munmap')
                       for symbol, dso in sample['frames'])
        diagnostics = {
            'mapping_rwsem': sum(s['period'] for s in samples if mapping_path(s)
                                 and contains(s, 'rwsem_down_write_slowpath')),
            'unknown_with_munmap': sum(s['period'] for s in samples
                                       if s['phase'] == 'unknown' and contains(s, '__x64_sys_munmap')),
            'rwsem_write_slowpath': sum(s['period'] for s in samples if contains(s, 'rwsem_down_write_slowpath')),
        }
        count = len(samples)
        weight = 'sample_weight'
    else:
        result = corten_aggregate.summarize((folder / 'counters.jsonl').read_text(), data)
        check(result['validity'] == 'valid', (folder, result['invalid_reasons']))
        check(result['collector']['clock'] == 'aster_time_monotonic_ns'
              and result['collector']['task_slots'] == 65536
              and result['scope']['cpu_ids'] == list(range(cpus))
              and result['boundary']['open_stack_entries'] == 0
              and result['accounting']['unknown_cpu_ns'] == 0, folder)
        diagnostics = {p['id'] + '_entries': p['entries'] for p in result['phases']}
        count = 0
        weight = 'exclusive_cpu_ns'
    weights = {p['id']: p[weight] for p in result['phases']}
    check(tuple(weights) == PHASES and min(weights.values()) >= 0 and sum(weights.values()) > 0, folder)
    return dict(launches=1, samples=count, **weights), diagnostics


def collect(root):
    profiles, overhead, traces, sizes = [], [], [], set()
    for system in ('linux', 'adv'):
        for repeat in range(1, 6):
            boots = {}
            for mode in ('control', 'profile'):
                boot = root / f'r{repeat}-{system}-{mode}'
                sizes.add(single(r'^Ready (\d+)$', (boot/'serial.log').read_text(errors='replace')))
                boots[mode] = {(row['workload'], row['workers']): row['rate']
                               for row in observations(boot, system, repeat, mode)}
            for workload in ('apache', 'leveldb'):
                for n in WIDTHS:
                    key = dict(system=system if system=='linux' else 'corten-adv',
                               workload=workload, workers=n, repeat=repeat)
                    weights, extra = phase_data(root/f'r{repeat}-{system}-profile'/'raw'/f'{workload}-{n}', system, workload, n)
                    active = boots['profile'][workload, n]
                    control = boots['control'][workload, n]
                    # Diagnostic columns are excluded from the CPU denominator.
                    profiles.append(dict(**key, **weights,
                                         unknown_with_munmap=extra.get('unknown_with_munmap', ''),
                                         mapping_rwsem=extra.get('mapping_rwsem', ''),
                                         mmap_entries=extra.get('mmap_entries', ''),
                                         munmap_entries=extra.get('munmap_entries', ''),
                                         control_rate=control, profile_rate=active))
                    traces.append(dict(**key, **extra))
                    overhead.append(dict(**key, control_rate=control, profile_rate=active,
                                         time_per_operation_change_pct=100*(control/active-1)))
    check(len(sizes) == 1 and len(profiles) == 100, 'incomplete or mismatched inputs')
    return profiles, overhead, traces


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    profiles, overhead, traces = collect(args.root)
    args.output.mkdir(parents=True, exist_ok=True)
    for name, rows in [('file-cpu-weights', profiles), ('file-overhead', overhead), ('file-traces', traces)]:
        with (args.output / (name+'.csv')).open('w', newline='') as f:
            keys = dict.fromkeys(k for row in rows for k in row)
            out = csv.DictWriter(f, keys, lineterminator='\n')
            out.writeheader()
            out.writerows(rows)


if __name__ == '__main__':
    main()
