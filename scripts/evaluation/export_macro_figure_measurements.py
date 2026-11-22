#!/usr/bin/env python3
"""Export selected ordinary macro cohorts and their paired Linux controls."""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
import re
import statistics
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent / 'paper_application'))
from application_protocol import FAMILIES, FREQUENCY, native_metrics, require


def boot_value(path, system, workload, workers, memory, mode='primary'):
    row = json.loads(path.read_bytes())
    require(row['status'] == 'passed' and row['mode'] == mode and row['system'] == system
          and row['workload'] == workload and row['qemu_exit'] in (0, 33), f'{path}: ordinary completion')
    guest = row['guest']
    require(guest['system'] == system and guest['guest_cpus'] == guest['actual_workers'] == workers
          and guest['memory_gib'] == memory,
          f'{path}: guest geometry')
    qmp = row['actual_qmp']
    cpus = qmp['vcpus']
    require(qmp['kvm'] == {'enabled': True, 'present': True} and qmp['all_vcpu_tids_owned']
          and qmp['memory']['base-memory'] == memory * 1024**3
          and {v['vcpu']['cpu-index'] for v in cpus} == set(range(workers))
          and len({v['vcpu']['thread-id'] for v in cpus}) == workers
          and len({v['host_cpu'] for v in cpus}) == len(cpus) == workers
          and all(v['verified_affinity'] == [v['host_cpu']] and v['actual_tsc_hz'] == FREQUENCY
                  for v in cpus), f'{path}: KVM or affinity')
    for stage in ('pre', 'post'):
        clock = row['clock'][stage]
        host = clock['host_interval_ns']
        mono = clock['guest_monotonic_ns']
        cycles = clock['tsc_cycles']
        require(.98e9 <= host <= 1.05e9 and mono > 0 and clock['expected_tsc_hz'] == FREQUENCY
                and not clock['scale_correction_applied']
                and .99 <= cycles / (host / 1e9 * FREQUENCY) <= 1.01
                and .99 <= mono / host <= 1.01
                and .99 <= cycles / (mono / 1e9 * FREQUENCY) <= 1.01, f'{path}: {stage} clock')
    serial = path.with_name('serial.log').read_text(errors='replace').replace('\r', '')
    family = workload.removesuffix('-tc')
    if family in FAMILIES:
        allocator = ('tc' if workload.endswith('-tc') else 'pt') if family in ('dedup', 'psearchy') else None
        arguments = f'{allocator} {workers}' if allocator else str(workers)
        require(row['command'] == f'umask 022; /test/corten_bench{family}.sh {arguments}', f'{path}: command')
        metric = native_metrics(serial, dict(family=family, actual_workers=workers, allocator=allocator))
        require(row['metric'] == metric, f'{path}: native metrics disagree')
        if family == 'jvm':
            launches = metric['launches']
            require(len(launches) == 5 and all(x['native_unit'] == 'ns' for x in launches), f'{path}: JVM launches')
            return statistics.mean(x['native_value'] / 1e6 for x in launches), 'ms'
        return metric['boot_value'], 'jobs/min'

    app = workload.removeprefix('parsec-')
    require(row['command'] == f'umask 022; /usr/bin/bash /test/corten_benchparsec.sh {app} {workers}'
          and serial.count(f'Running application: {app} with {workers} threads\n') == 1, f'{path}: PARSEC command')
    values = re.findall(r'\[Result Summary\]\s*(\d+),\s*([\d.]+)', serial)
    require(len(values) == 1 and int(values[0][0]) == workers, f'{path}: PARSEC output')
    value = float(values[0][1]) / 60
    require(value == row['metric']['boot_value'] and row['metric']['unit'] == 'jobs/min', f'{path}: PARSEC units')
    return value, 'jobs/min'


def export(runs, selection):
    cells = defaultdict(list)
    for cell in selection['cells']:
        cells[cell['series']].append(cell)
    output = {}
    for series, requested in cells.items():
        require(series not in ('', '.', '..') and Path(series).name == series, f'invalid series {series}')
        plan = selection['panels'][series]
        images, repeats, workers = plan['images'], plan['repeats'], plan['workers']
        require('linux' in images and len(set(images)) == len(images) and repeats >= 1
              and plan['memory'] == max(64, 2 * workers), f'{series}: invalid plan')
        auxiliary = set(plan.get('auxiliary_images', ()))
        require(auxiliary <= set(images) and 'linux' not in auxiliary
                and not any(c['image'] in auxiliary for c in requested), f'{series}: auxiliary image selected')
        trials = {}
        for folder in sorted((runs / series).iterdir()):
            if not folder.is_dir():
                continue
            rep, _, image = folder.name.split('-', 2)
            key = int(rep), image
            require(key not in trials, f'{folder}: duplicate repeat')
            mode = 'profile' if image in auxiliary else 'primary'
            trials[key] = boot_value(folder / 'result.json', image, plan['workload'], workers, plan['memory'], mode)
        require(set(trials) == {(i, s) for s in images for i in range(1, repeats + 1)}, f'{series}: incomplete cohort')
        units = {unit for _, unit in trials.values()}
        require(len(units) == 1, f'{series}: inconsistent units')
        aggregate = statistics.mean if plan['workload'] == 'jvm' else statistics.median
        values = {s: aggregate(trials[i, s][0] for i in range(1, repeats + 1)) for s in images}
        require(all(math.isfinite(v) and v > 0 for v in values.values()), f'{series}: invalid values')
        workload = plan['workload']
        app = workload.removesuffix('-tc').removeprefix('parsec-')
        family = app if workload.removesuffix('-tc') in FAMILIES else 'parsec'
        for cell in requested:
            key = cell['family'], cell['workload'], cell['system'], cell['workers']
            require(key[:2] == (family, app) and cell['workers'] == workers and key not in output,
                  f'{series}: duplicate or wrong cell')
            require(cell['system'].startswith('linux') == (cell['image'] == 'linux'),
                  f'{series}: Linux control label differs from the actual image')
            output[key] = (*key, repeats, next(iter(units)), values[cell['image']], values['linux'])
    return [output[k] for k in sorted(output)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=Path, required=True)
    parser.add_argument('--selection', type=Path, required=True, help='cells and their declared complete panel configurations')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    rows = export(args.runs, json.loads(args.selection.read_bytes()))
    with tempfile.NamedTemporaryFile(mode='w', newline='', dir=args.output.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            writer = csv.writer(stream)
            writer.writerow(('family', 'workload', 'system', 'workers', 'boots', 'unit', 'value', 'matched_linux'))
            writer.writerows(rows)
            stream.flush()
            tmp.replace(args.output)
        finally:
            tmp.unlink(missing_ok=True)
    print(f'Exported {len(rows)} measured cells')


if __name__ == '__main__':
    main()
