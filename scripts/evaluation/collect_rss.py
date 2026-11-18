#!/usr/bin/env python3
"""Sample Linux/Corten process-tree RSS with PID-reuse protection and raw samples."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import signal
import subprocess
import time


FIELDS = ('VmRSS', 'VmHWM', 'VmSize', 'VmPTE', 'RssAnon', 'RssFile', 'RssShmem')


def process(pid, smaps=False):
    try:
        base = Path('/proc') / str(pid)
        # comm may contain spaces and parentheses; fields after its final ')' are stable.
        stat = (base / 'stat').read_text().rsplit(')', 1)[1].split()
        value = {'pid': int(pid), 'ppid': int(stat[1]), 'start_ticks': int(stat[19])}
        for line in (base / 'status').read_text().splitlines():
            key, _, text = line.partition(':')
            if key in ('Cpus_allowed_list', 'Mems_allowed_list'):
                value[key] = text.strip()
            elif key == 'Threads':
                value['thread_count'] = int(text.strip())
            if key in FIELDS:
                number, unit = text.split()
                if unit != 'kB':
                    raise ValueError('Unexpected proc status unit: ' + unit)
                value[key + '_bytes'] = int(number) * 1024
        if smaps:
            try:
                for line in (base / 'smaps_rollup').read_text().splitlines():
                    key, _, text = line.partition(':')
                    if key in ('Rss', 'Pss'):
                        number, unit = text.split()
                        if unit != 'kB':
                            raise ValueError('Unexpected smaps unit: ' + unit)
                        value['smaps_' + key + '_bytes'] = int(number) * 1024
            except OSError as error:
                value['smaps_error'] = str(error)
        final_stat = (base / 'stat').read_text().rsplit(')', 1)[1].split()
        if int(final_stat[19]) != value['start_ticks']:
            return None
        return value
    except (OSError, ProcessLookupError):
        return None


def sample(root_pid, known, smaps=False):
    records = {}
    for path in Path('/proc').iterdir():
        if path.name.isdecimal() and (record := process(path.name)):
            records[record['pid']] = record
    # Keep previously observed descendants after their parent exits, unless PID reused.
    selected = {pid for pid, record in records.items()
                if (pid, record['start_ticks']) in known or pid == root_pid and not known}
    while True:
        children = {pid for pid, record in records.items() if record['ppid'] in selected}
        new = children - selected
        if not new:
            break
        selected.update(new)
    result = [records[pid] for pid in sorted(selected)]
    if smaps:
        result = [updated if (updated := process(record['pid'], True)) and updated['start_ticks'] == record['start_ticks'] else record for record in result]
    known.update((record['pid'], record['start_ticks']) for record in result)
    return result


def complete_sum(records, field):
    """An absent process/field is unknown, never an observed zero."""
    return sum(row[field] for row in records) if records and all(field in row for row in records) else None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--workload-id', required=True)
    ap.add_argument('--system-label', default=platform.system().lower())
    ap.add_argument('--boot-run-id', help='Runner invocation identifying the shared guest boot')
    ap.add_argument('--proc-profile', choices=('linux', 'corten'), default='linux',
                    help='Known proc/rusage support; Corten maxrss is an unimplemented zero')
    ap.add_argument('--interval-ms', type=float, default=20)
    ap.add_argument('--smaps-rollup', action='store_true', help='Also page-walk RSS/PSS; more accurate and more intrusive')
    ap.add_argument('--full-descendants', action='store_true', help='Opt-in Linux subreaper lifetime and owned-process cleanup')
    ap.add_argument('--no-sampling', action='store_true', help='Matched process timing control without proc scans')
    ap.add_argument('--threads', type=int, help='Explicit workload thread count, distinct from guest CPU count')
    ap.add_argument('--timeout', type=float, default=3600)
    ap.add_argument('command', nargs=argparse.REMAINDER)
    args = ap.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command or args.interval_ms <= 0 or args.timeout <= 0:
        ap.error('Command, positive interval and timeout required')
    if args.full_descendants:
        from collect_rss_tree import collect
        return collect(args, command)
    args.output.mkdir(parents=True, exist_ok=False)
    begin = time.monotonic_ns()
    sampler_start = resource.getrusage(resource.RUSAGE_SELF)
    known = set()
    count = 0
    peak = None
    peak_at = None
    peak_pt = None
    peak_smaps = None
    peak_pss = None
    peak_threads = None
    scan_durations = []
    missed = 0
    intervals = []
    previous = None
    timed_out = False
    with (args.output / 'stdout').open('wb') as out, (args.output / 'stderr').open('wb') as err, \
            (args.output / 'samples.jsonl').open('w') as samples:
        proc = subprocess.Popen(command, stdout=out, stderr=err, start_new_session=True)
        if args.no_sampling:
            try:
                proc.wait(timeout=args.timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
        while True:
            if args.no_sampling:
                break
            stamp = time.monotonic_ns()
            if previous is not None:
                intervals.append(stamp - previous)
            previous = stamp
            records = sample(proc.pid, known, args.smaps_rollup)
            scan_end = time.monotonic_ns()
            scan_durations.append(scan_end - stamp)
            total = complete_sum(records, 'VmRSS_bytes')
            pt = complete_sum(records, 'VmPTE_bytes')
            exact = complete_sum(records, 'smaps_Rss_bytes')
            pss = complete_sum(records, 'smaps_Pss_bytes')
            observed_threads = complete_sum(records, 'thread_count')
            if observed_threads is not None:
                peak_threads = max(peak_threads or 0, observed_threads)
            if exact is not None:
                peak_smaps = max(peak_smaps or 0, exact)
            if pss is not None:
                peak_pss = max(peak_pss or 0, pss)
            if total is not None and (peak is None or total > peak):
                peak, peak_at = total, stamp
            if pt is not None:
                peak_pt = max(peak_pt or 0, pt)
            samples.write(json.dumps({'monotonic_ns': stamp, 'processes': records,
                                      'scan_end_monotonic_ns': scan_end, 'scan_duration_ns': scan_end - stamp,
                                      'sum_rss_bytes': total, 'sum_pte_bytes': pt,
                                      'sum_smaps_rss_bytes': exact, 'sum_smaps_pss_bytes': pss}) + '\n')
            count += 1
            if not records:
                missed += 1
            if proc.poll() is not None:
                break
            if stamp - begin > args.timeout * 1e9:
                timed_out = True
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
                break
            remaining = args.interval_ms / 1000 - (time.monotonic_ns() - stamp) / 1e9
            if remaining > 0:
                time.sleep(remaining)
    end = time.monotonic_ns()
    sampler_end = resource.getrusage(resource.RUSAGE_SELF)
    child_usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    report = {'schema_version': 2, 'workload_id': args.workload_id, 'command': command,
              'system_label': args.system_label, 'proc_profile': args.proc_profile,
              'boot_run_id': args.boot_run_id, 'replication_unit': 'process execution within a guest boot',
              'workload_threads': args.threads, 'sampling_enabled': not args.no_sampling,
              'peak_observed_thread_count': peak_threads,
              'sampler_allowed_guest_cpus': sorted(os.sched_getaffinity(0)),
              'initial_workload_affinity': 'inherits collector allowed CPUs at exec; application may subsequently set per-thread affinity',
              'elapsed_seconds': (end - begin) / 1e9,
              'sampler_cpu_seconds': sampler_end.ru_utime + sampler_end.ru_stime - sampler_start.ru_utime - sampler_start.ru_stime,
              'waited_workload_user_cpu_seconds': child_usage.ru_utime,
              'waited_workload_system_cpu_seconds': child_usage.ru_stime,
              'waited_process_maxrss_bytes': child_usage.ru_maxrss * 1024 if args.proc_profile == 'linux' else None,
              'raw_waited_ru_maxrss': child_usage.ru_maxrss,
              'raw_waited_ru_maxrss_unit': 'KiB' if args.proc_profile == 'linux' else 'unsupported placeholder',
              'waited_process_maxrss_scope': ('Linux RUSAGE_CHILDREN maximum single-process RSS across waited descendants; not simultaneous summed tree RSS'
                                             if args.proc_profile == 'linux' else 'unsupported: Corten rusage leaves maxrss as a zero placeholder'),
              'process_scope': 'root_and_observed_descendants_until_root_exit',
              'shared_page_policy': 'RSS counts each mapping in each process; PSS apportions sharing when requested',
              'system': platform.uname()._asdict(), 'exit_status': proc.returncode,
              'timed_out': timed_out, 'begin_monotonic_ns': begin, 'end_monotonic_ns': end,
              'requested_interval_ms': args.interval_ms, 'samples': count, 'empty_samples': missed,
              'mean_actual_interval_ms': sum(intervals) / len(intervals) / 1e6 if intervals else None,
              'max_actual_interval_ms': max(intervals) / 1e6 if intervals else None,
              'sampled_peak_sum_rss_bytes': peak, 'peak_monotonic_ns': peak_at,
              'sampled_peak_sum_pte_bytes': peak_pt,
              'smaps_rollup_enabled': args.smaps_rollup, 'sampled_peak_sum_smaps_rss_bytes': peak_smaps,
              'sampled_peak_sum_smaps_pss_bytes': peak_pss,
              'total_scan_seconds': sum(scan_durations) / 1e9,
              'max_scan_ms': max(scan_durations) / 1e6 if scan_durations else None,
              'observed_processes': [{'pid': pid, 'start_ticks': ticks} for pid, ticks in sorted(known)],
              'limitations': ['Sampled peak can miss short-lived processes and peaks between samples.',
                              'Linux status RSS counters may lag; optional smaps_rollup performs a more expensive page-table walk.',
                              'Summed process RSS counts shared pages once per process; it is not unique physical memory.',
                              'Process observations within a scan are sequential, not an atomic process-tree snapshot.',
                              'Collection ends when the root command exits; it must wait for its workload descendants.',
                              'No live post-work quiescent snapshot is available from workloads that exit immediately; final wait rusage is retained separately.',
                              'VmPTE excludes VMA and other kernel heap metadata; it is not total MM metadata.',
                              'Sampler overhead requires paired uninstrumented trials.',
                              'Historical RSS CSV sampling period, process scope and units are undocumented.'],
              'artifacts': []}
    for name in ('stdout', 'stderr', 'samples.jsonl'):
        data = (args.output / name).read_bytes()
        report['artifacts'].append({'path': name, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    (args.output / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'output': str(args.output), 'exit_status': proc.returncode, 'samples': count,
                      'sampled_peak_sum_rss_bytes': peak, 'timed_out': timed_out}))
    return 124 if timed_out else proc.returncode


if __name__ == '__main__':
    raise SystemExit(main())
