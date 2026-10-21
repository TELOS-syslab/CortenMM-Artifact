#!/usr/bin/env python3
"""Run inside the Linux guest: inherited CPU-clock samples, raw data, honest limits."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import time
import uuid
from account import artifact
from perf_samples import summarize


def launch():
    # This branch is executed as perf's child; exec preserves root PID and inheritance.
    marker = Path(sys.argv[2])
    command = sys.argv[3:]
    marker.write_text(json.dumps({'root_pid': os.getpid(), 'begin_ns': time.monotonic_ns()}))
    os.execvp(command[0], command)


def run(argv, stdout, stderr, timeout):
    with stdout.open('w') as out, stderr.open('w') as err:
        proc = subprocess.Popen(argv, stdout=out, stderr=err, start_new_session=True)
        try:
            return proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            return 124


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', required=True, type=Path)
    ap.add_argument('--workload-id', required=True)
    ap.add_argument('--metadata', type=Path, help='additional workload/source/input identities')
    ap.add_argument('--frequency', type=int, default=199)
    ap.add_argument('--timeout', type=float, default=3600)
    ap.add_argument('--vmlinux', type=Path)
    ap.add_argument('--serial-export', action='store_true', help='base64 tar.gz all raw files to captured serial')
    ap.add_argument('--location', choices=('guest', 'host-diagnostic'), default='guest')
    ap.add_argument('command', nargs=argparse.REMAINDER)
    a = ap.parse_args()
    command = a.command[1:] if a.command[:1] == ['--'] else a.command
    if not command or a.frequency <= 0 or a.timeout <= 0:
        ap.error('positive frequency/timeout and command required')
    a.output.mkdir(parents=True, exist_ok=False)
    d = a.output.resolve()
    meta = json.loads(a.metadata.read_text()) if a.metadata else {}
    meta.update(schema_version=1, run_id=str(uuid.uuid4()), workload_id=a.workload_id,
                system='linux', execution_location=a.location, uname=platform.uname()._asdict())
    perf = shutil.which('perf')
    script_dir = Path(__file__).resolve().parent
    meta['collector_sources'] = [artifact(script_dir / name, 'python') for name in
                                 ['collect_linux.py', 'perf_samples.py', 'account.py', 'transport.py']]
    executable = shutil.which(command[0])
    if executable:
        meta['command_executable'] = artifact(executable, 'executable')
    if perf:
        meta['perf_executable'] = artifact(perf, 'executable')
    meta['collector'] = dict(kind='perf_cpu_clock_samples', version=1, clock='CLOCK_MONOTONIC',
                             enabled=True, frequency_hz=a.frequency, event='cpu-clock',
                             inherited=True, callgraph='fp', weight_unit='cpu-clock event period (ns)',
                             measured_cpu_ns=False, privilege_source='PERF_RECORD_MISC cpumode',
                             scope_limit='process and inherited descendants; async remote work excluded')
    try:
        max_stack = int(Path('/proc/sys/kernel/perf_event_max_stack').read_text())
    except (OSError, ValueError):
        max_stack = 127
    meta['collector']['max_stack'] = max_stack
    begin = time.monotonic_ns()
    if perf:
        (d / 'perf-version.txt').write_text(subprocess.run([perf, '--version'], capture_output=True, text=True).stdout)
    for name, path in [('perf_event_paranoid', '/proc/sys/kernel/perf_event_paranoid'),
                       ('kptr_restrict', '/proc/sys/kernel/kptr_restrict'),
                       ('kernel-config', '/proc/config.gz')]:
        try:
            (d / name).write_bytes(Path(path).read_bytes())
        except OSError:
            pass
    if perf is None:
        status = 127
        (d / 'record.stderr').write_text('perf is unavailable\n')
    else:
        argv = [perf, 'record', '--sample-cpu', '--clockid', 'mono', '-e', 'cpu-clock',
                '-F', str(a.frequency), '-g', '-o', str(d / 'perf.data'), '--', sys.executable,
                str(Path(__file__).resolve()), '--exec', str(d / 'window-start.json'), *command]
        meta['collector']['record_argv'] = argv
        status = run(argv, d / 'workload.stdout', d / 'record.stderr', a.timeout)
    end = time.monotonic_ns()
    marker = json.loads((d / 'window-start.json').read_text()) if (d / 'window-start.json').exists() else {}
    meta['window'] = dict(id=meta['run_id'], definition='whole exec process and inherited descendants; end is perf return bound',
                          begin_ns=marker.get('begin_ns', begin), end_ns=end, command=command, exit_status=status,
                          benchmark_internal_region=False, includes_exec=True)
    meta['scope'] = dict(kind='inherited_process_tree', root_pid=marker.get('root_pid'))
    errors = []
    if status:
        errors.append(f'perf/workload exit status {status}; see raw stderr')
    script_text = ''
    if perf and (d / 'perf.data').exists() and (d / 'perf.data').stat().st_size:
        argv = [perf, 'script', '-i', str(d / 'perf.data'), '--ns', '--show-lost-events',
                '-F', 'pid,tid,cpu,time,period,event,misc,ip,sym,dso', '--max-stack', str(max_stack)]
        if a.vmlinux:
            argv += ['--vmlinux', str(a.vmlinux)]
            meta['vmlinux'] = artifact(a.vmlinux, 'ELF')
        rc = run(argv, d / 'perf-script.txt', d / 'script.stderr', 120)
        if rc:
            errors.append(f'perf script failed: {rc}')
        script_text = (d / 'perf-script.txt').read_text()
        for subcmd, output in [(['buildid-list'], 'buildids.txt'), (['report', '--header-only'], 'perf-header.txt'),
                               (['script', '--show-task-events', '--show-lost-events'], 'task-events.txt')]:
            run([perf, *subcmd, '-i', str(d / 'perf.data')], d / output, d / (output + '.stderr'), 120)
        # Debug mode independently checks lost records and ordering; preserve diagnostics.
        debug_status = run([perf, 'script', '-d', '-i', str(d / 'perf.data')],
                           d / 'debug.stdout', d / 'debug.stderr', 120)
        if debug_status:
            errors.append(f'perf event integrity check failed: {debug_status}')
        debug = (d / 'debug.stderr').read_text()
        if 'lost' in debug.lower() and not __import__('re').search(r'lost events\s*:\s*0\b', debug):
            errors.append('perf debug reports possible loss; inspect debug.stderr')
    out, samples = summarize(meta, script_text, max_stack=max_stack)
    out['invalid_reasons'].extend(errors)
    out['validity'] = 'valid' if not out['invalid_reasons'] else 'invalid'
    (d / 'metadata.json').write_text(json.dumps(meta, indent=2) + '\n')
    (d / 'samples.jsonl').write_text(''.join(json.dumps(s) + '\n' for s in samples))
    out['raw_artifacts'] = [artifact(p, 'perf.data' if p.name == 'perf.data' else 'text')
                            for p in sorted(d.iterdir()) if p.is_file()]
    (d / 'summary.json').write_text(json.dumps(out, indent=2) + '\n')
    print(json.dumps({'output': str(d), 'validity': out['validity'], 'samples': len(samples), 'exit_status': status}))
    if a.serial_export:
        from transport import export
        export(d)
    return 0 if out['validity'] == 'valid' else 2


if __name__ == '__main__':
    if sys.argv[1:2] == ['--exec']:
        launch()
    else:
        raise SystemExit(main())
