"""Check the Linux allocator runs and export time series for the paper."""
import argparse
import csv
import json
import math
from pathlib import Path
import random
import re
import statistics
import sys

from collect_rss_tree import key, total
from track_rss import APPS, ROUNDS, command, trials

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'file_macro'))
from boot import rss_command
from export import check, single, verify_vm

CONTROL = ('workload allocator sampling repeat rate_jobs_hour workers guest_vcpus '
           'guest_memory_gib root_exit_status complete_echild_lifetime all_observed_exits_zero '
           'samples nonempty_samples interval_ms').split()
CURVE = 'workload allocator repeat sample_index seconds rss_bytes'.split()


def check_boot(path, app, repeat):
    verify_vm(path, 64)
    cmd, guest = json.loads((path / 'config.json').read_text())
    check(cmd[cmd.index('-smp') + 1] == '64,sockets=1,cores=64,threads=1'
          and cmd[cmd.index('-kernel') + 1] == 'common/bzImage'
          and any('common/benchmark-disk.img,snapshot=on' in arg for arg in cmd)
          and guest == rss_command(app, repeat), path)
    log = (path / 'serial.log').read_text()
    check((path / 'exit').read_text() == '0' and single(r'^FILE_RC=(.*)$', log) == '0', path)
    clocks = json.loads((path / 'clocks.json').read_text())
    markers = re.findall(r'^CLOCK_END (\d+) (\d+)$', log, re.M)
    check(len(clocks) == 2 and [list(map(int, pair)) for pair in markers] == [c[1:] for c in clocks], path)
    for elapsed, cycles, ns in clocks:
        check(.99 <= cycles / (elapsed * 2.25) <= 1.01 and .99 <= ns / elapsed <= 1.01, path)


def throughput(trial, app):
    text = (trial / 'stdout').read_text()
    check(not (trial / 'stderr').read_bytes(), trial)
    if app == 'dedup':
        check(all(s in text for s in ('767.71 MB', '156.06 MB', '4.92x', '4.07 KB',
                                      '68.25%', '242.51 MB', '151.89 MB', '2.67%')), trial)
        rate = single(r'^\[Result Summary\]64, ([0-9.]+)\s*$', text)
    else:
        check(single(r'^\s*(\d+):\s*[0-9.]+u\s+[0-9.]+s\s+[0-9.]+r.*?throughput:', text) == '64', trial)
        rate = single(r'^total throughput:\s*([0-9.]+)\s+jobs/hour\s*$', text)
    rate = float(rate)
    check(math.isfinite(rate) and rate > 0, trial)
    return rate


def samples(trial, summary):
    begin = summary['begin_monotonic_ns']
    previous = begin - 1
    points = []
    with (trial / 'samples.jsonl').open() as stream:
        for line in stream:
            scan = json.loads(line)
            stamp = scan['monotonic_ns']
            check(previous < stamp <= scan['scan_end_monotonic_ns'] <= summary['end_monotonic_ns'], trial)
            previous = stamp
            value = total(scan['processes'], 'VmRSS_bytes')
            check(value == scan['sum_rss_bytes'] and (value is None or value >= 0), trial)
            points.append(((stamp - begin) / 1e9, value))
    values = [v for _, v in points if v is not None]
    check(len(points) == summary['samples'] and len(values) == summary['nonempty_samples']
          and len(points) - len(values) == summary['empty_samples']
          and max(values, default=None) == summary['sampled_peak_sum_rss_bytes'], trial)
    if summary['sampling_enabled']:
        check(len(values) >= 10 and max(values) > 0, trial)
    else:
        check(not points, trial)
    return points


def read_boot(path, app, repeat, seen):
    check_boot(path, app, repeat)
    folder = path / 'results'
    if app == 'psearchy':
        check(json.loads((folder / 'input').read_text()) == [33315, 386027613], folder)
    boots = set()
    previous = 0
    rows, curves = [], []
    for alloc, mode in trials(repeat):
        trial = folder / f'{alloc}-{mode}'
        s = json.loads((trial / 'summary.json').read_text())
        check(s['system_label'] == s['proc_profile'] == 'linux' and s['system']['release'] == '6.13.8'
              and s['workload_id'] == app and s['boot_run_id'] == f'{app}-{repeat}'
              and s['command'] == command(app, alloc) and s['workload_threads'] == 64
              and s['sampler_allowed_guest_cpus'] == list(range(64)) and s['requested_interval_ms'] == 20
              and s['sampling_enabled'] == (mode == 'status') and not s['smaps_rollup_enabled'], trial)
        check(previous < s['begin_monotonic_ns'] < s['end_monotonic_ns'], trial)
        previous = s['end_monotonic_ns']
        boots.add(s['guest_boot_id'])
        check(s['status'] == 'passed' and s['exit_status'] == 0 and s['full_descendants']
              and s['all_descendants_reaped'] and not s['timed_out'] and not s['interrupted_signal'], trial)
        events = [json.loads(line) for line in (trial / 'process-events.jsonl').read_text().splitlines()]
        exits = [e for e in events if e['event'] == 'owned_process_reaped']
        reaped = {key(e['identity']) for e in exits}
        check(any(e['event'] == 'owned_tree_echild' for e in events)
              and key(s['root_identity']) in reaped and len(reaped) == len(exits)
              and reaped == {key(p) for p in s['reaped_processes']}
              and all(e['wait_status'] == e['exit_code'] == 0 for e in exits)
              and all(p['exit_code'] == 0 for p in s['reaped_processes']), trial)
        points = samples(trial, s)
        rows.append([app, alloc, mode, max(1, repeat), throughput(trial, app), 64, 64, 128,
                     0, 'true', 'true', len(points), s['nonempty_samples'], 20])
        if repeat:
            curves.extend([app, alloc, repeat, i, t, value] for i, (t, value) in enumerate(points))
    check(len(boots) == 1 and all(boots) and not seen.intersection(boots), path)
    seen.update(boots)
    return rows, curves


def cohort(directory, rounds, seen):
    rows, curves = [], []
    for repeat in rounds:
        for app in APPS:
            controls, points = read_boot(directory / f'{app}-{repeat}', app, repeat, seen)
            rows.extend(controls)
            curves.extend(points)
    rates = {(app, alloc, mode, r): rate for app, alloc, mode, r, rate, *_ in rows}
    for app in APPS:
        for alloc in ('pt', 'tc'):
            ratios = [rates[app, alloc, 'status', r] / rates[app, alloc, 'none', r]
                      for r in range(1, len(rounds) + 1)]
            lower = ratios[0]
            if len(ratios) > 1:
                rng = random.Random(0)
                lower = sorted(statistics.median(rng.choices(ratios, k=len(ratios)))
                               for _ in range(5000))[124]
            check(lower >= .95, f'{app} {alloc} sampled/control throughput lower bound {lower:.4f} < 0.95')
    return rows, curves


def write(path, header, rows):
    with path.open('x', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(header)
        writer.writerows(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check-pilot', action='store_true')
    action.add_argument('--export', type=Path, metavar='TABLES')
    args = parser.parse_args()
    seen = set()
    pilot, _ = cohort(args.directory, [0], seen)
    if args.export:
        controls, curves = cohort(args.directory, ROUNDS, seen)
        args.export.mkdir(parents=True)
        write(args.export / 'rss-functional.csv', CONTROL, pilot)
        write(args.export / 'rss-processes.csv', CONTROL, controls)
        write(args.export / 'rss-curves.csv', CURVE, curves)
