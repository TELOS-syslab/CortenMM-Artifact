#!/usr/bin/env python3
"""Immutable, resumable independently booted native timing/breakdown matrix.

Run in QEMU's PID namespace. Planning/dry-run never starts a VM. Execution must
be scheduled by the coordinator with exclusive access to the shared VM slot.
"""
import argparse
import csv
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
EVALUATION_SOURCES = ('scripts/evaluation/run_vm.py', 'scripts/evaluation/results_disk.py',
                      'scripts/evaluation/summarize.py', 'scripts/step_by_step_scripts/start_linux.sh')
WORKLOADS = ['jvm', 'metis', 'dedup-pt', 'psearchy-pt', 'dedup-tc', 'psearchy-tc']


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b''):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    with Path(path).open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')


def paper_threads(path):
    with Path(path).open() as stream:
        rows = list(csv.DictReader(stream))
    sets = [{int(r['threads']) for r in rows if r['family'] == family}
            for family in ['jvm', 'metis', 'dedup', 'psearchy']]
    if not sets[0] or any(s != sets[0] for s in sets):
        raise ValueError('Paper native families do not have identical thread sets')
    return sorted(sets[0])


def artifact_specs(config, systems, purposes):
    specs = [('benchmark_disk', config['benchmark_disk'])]
    for system in systems:
        cfg = config['systems'][system]
        if system == 'linux':
            specs.extend((f'{system}.{key}', cfg[key]) for key in ['kernel', 'archive'])
        else:
            keys = set()
            if any(p in purposes for p in ('main', 'overhead')): keys.add('disabled_iso')
            if any(p in purposes for p in ('breakdown', 'overhead')): keys.add('enabled_iso')
            specs.extend((f'{system}.{key}', cfg[key]) for key in sorted(keys))
    for name, spec in specs:
        if not isinstance(spec, dict) or not spec.get('path') or len(spec.get('sha256', '')) != 64:
            raise ValueError(f'{name}: explicit path and SHA256 required')
    return dict(specs)


def make_plan(config, threads, purposes, repetitions, systems, workloads, jvm_launches):
    if repetitions < 1 or jvm_launches < 1 or not threads or min(threads) < 1:
        raise ValueError('Positive threads/repetitions/launches required')
    if not config.get('environment_label') or not config.get('provenance'):
        raise ValueError('An explicit environment_label and source/build provenance are required')
    for label, values in [('threads',threads),('purposes',purposes),('systems',systems),('workloads',workloads)]:
        if not values or len(values) != len(set(values)): raise ValueError(f'{label} must be nonempty and unique')
    specs = artifact_specs(config, systems, purposes)
    jobs = []
    for repetition in range(1, repetitions + 1):
        for ti, count in enumerate(threads):
            offset = (repetition - 1 + ti) % len(systems)
            order = systems[offset:] + systems[:offset]
            for purpose in purposes:
                controls = ['disabled', 'inactive', 'active'] if purpose == 'overhead' else [
                    'disabled' if purpose == 'main' else 'active']
                offset_control = (repetition - 1 + ti) % len(controls)
                controls = controls[offset_control:] + controls[:offset_control]
                for state in controls:
                    for system in order:
                        # Linux has no feature-enabled/inactive kernel distinction.
                        if system == 'linux' and state == 'inactive': continue
                        job_id = f'{purpose}-{system}-t{count:03d}-r{repetition:02d}-{state}'
                        jobs.append(dict(id=job_id, purpose=purpose, system=system, threads=count,
                                         cpus=count, repetition=repetition, collector_state=state,
                                         workloads=workloads, jvm_launches=jvm_launches if purpose == 'breakdown' else 1))
    collector_sources = {str(p):digest(p) for p in sorted((ROOT/'scripts/breakdown').glob('*.py'))}
    collector_sources.update({str(p):digest(p) for p in sorted((ROOT/'scripts/breakdown').glob('*.sh'))})
    collector_sources.update({str(ROOT/p):digest(ROOT/p) for p in EVALUATION_SOURCES})
    return dict(schema_version=2, config=config, artifacts=specs, collector_sources=collector_sources, jobs=jobs,
                independent_unit='VM boot; JVM windows within one boot are clustered',
                order='Rotate system and control order by repetition and thread index',
                main_timing='feature-disabled kernel, no collection; native program timers only',
                exact_linux_phase_ns=None)


def guest_script(job, config):
    argv = ['python3', '/results/collector/guest_native.py', '--system', job['system'],
            '--threads', str(job['threads']), '--collector-state', job['collector_state'],
            '--purpose', job['purpose'], '--trial-id', job['id'],
            '--repetition', str(job['repetition']), '--jvm-launches', str(job['jvm_launches']),
            '--jvm-min-samples', str(config.get('jvm_min_samples', 1000) if job['purpose'] == 'breakdown' else 0),
            '--jvm-max-launches', str(config.get('jvm_max_launches', 200)),
            '--frequency', str(config.get('frequency_hz', 199)),
            '--workload-timeout', str(config.get('workload_timeout', 1800)),
            '--workloads', *job['workloads']]
    return '#!/bin/sh\nset -eu\n' + shlex.join(argv) + '\n'


def invocation(job, config, script, output):
    argv = [sys.executable, str(ROOT/'scripts/breakdown/run_guest.py'), '--system', job['system'],
            '--output', str(output), '--script', str(script), '--cpus', str(job['cpus']),
            '--memory-gib', str(config.get('memory_gib', 64)), '--qmp-port', str(config.get('qmp_port', 15351)),
            '--timeout', str(config.get('vm_timeout', 14400)),
            '--benchmark-disk', config['benchmark_disk']['path']]
    cfg = config['systems'][job['system']]
    if job['system'] == 'linux':
        argv += ['--kernel', cfg['kernel']['path'], '--archive', cfg['archive']['path']]
    else:
        key = 'disabled_iso' if job['collector_state'] == 'disabled' else 'enabled_iso'
        argv += ['--iso', cfg[key]['path']]
    if job['collector_state'] != 'active': argv += ['--skip-summary']
    return argv


def validate_run(run, job):
    """Require clean VM termination, complete trials, timers, profiles, and CPU scope."""
    from report_native import native_metrics
    errors = []
    vm = json.loads((run/'vm/result.json').read_text())
    if vm.get('status') != 'passed' or vm.get('guest_exit_code') != 0: errors.append('VM failed')
    # Linux's launcher execs QEMU; Corten launches QEMU directly with isa-debug-exit.
    expected_exit = 0 if job['system'] == 'linux' else 33
    if type(vm.get('launcher_exit_code')) is not int or vm['launcher_exit_code'] != expected_exit:
        errors.append(f'VM termination failed: expected launcher exit {expected_exit}')
    # run_vm omits this flag on a clean shutdown and sets it on shutdown timeout.
    if vm.get('forced_shutdown', False) is not False: errors.append('VM shutdown was forced')
    base = run/'recovered/native'
    batch = json.loads((base/'batch-plan.json').read_text())
    expected = batch['expected_trials']
    minimum_count = len(job['workloads']) + (job['jvm_launches']-1 if 'jvm' in job['workloads'] else 0)
    adaptive = batch.get('adaptive_jvm', {}).get('enabled', False)
    if len(expected) < minimum_count or (not adaptive and len(expected) != minimum_count):
        errors.append('unexpected planned trial count')
    for name in expected:
        directory = base/name
        try:
            trial = json.loads((directory/'trial.json').read_text())
            if trial['exit_status'] != 0: errors.append(f'{name}: workload failed')
            if trial['collector_state'] != job['collector_state'] or trial['threads'] != job['threads']:
                errors.append(f'{name}: trial configuration mismatch')
            metrics = native_metrics(directory, trial['workload_id'])
            if not metrics or any(m['threads'] != job['threads'] or m['value'] <= 0 for m in metrics):
                errors.append(f'{name}: missing or inconsistent native metric')
            if job['collector_state'] == 'active':
                summary_path = directory/'summary.json' if job['system'] == 'linux' else run/'parsed/native'/name/'summary.json'
                summary = json.loads(summary_path.read_text())
                if summary['validity'] != 'valid': errors.append(f'{name}: invalid profile')
                if job['system'] != 'linux':
                    if len(summary['scope']['cpu_ids']) != job['cpus']: errors.append(f'{name}: CPU scope mismatch')
                    if summary['accounting'].get('unknown_cpu_ns', 0): errors.append(f'{name}: unknown CPU time')
        except (OSError, ValueError, KeyError) as error:
            errors.append(f'{name}: {error}')
    return errors


def execute(directory, maximum=None, retry=False):
    plan_path = directory/'plan.json'
    plan = json.loads(plan_path.read_text())
    saved_hash = (directory/'plan.sha256').read_text().strip()
    if digest(plan_path) != saved_hash: raise ValueError('Matrix plan changed after creation')
    if plan.get('schema_version') != 2:
        raise ValueError('This executor requires a fresh schema-v2 plan; preserve historical plans/results')
    for path, expected_hash in plan.get('collector_sources', {}).items():
        if digest(path) != expected_hash: raise ValueError(f'Collector source changed after planning: {path}')
    for name, spec in plan['artifacts'].items():
        if digest(spec['path']) != spec['sha256']: raise ValueError(f'Artifact changed: {name}')
    # This lock protects matrix processes, not other evaluation tools; coordinator
    # exclusive-slot scheduling remains necessary.
    with Path('/tmp/cortenmm-breakdown-matrix-vm.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        completed = 0
        for job in plan['jobs']:
            unit = directory/'jobs'/job['id']
            unit.mkdir(parents=True, exist_ok=True)
            previous = sorted(unit.glob('attempt-*/status.json'))
            if previous and json.loads(previous[-1].read_text()).get('status') == 'passed': continue
            existing = sorted(unit.glob('attempt-*'))
            if existing and not retry:
                raise ValueError(f'{job["id"]}: prior failed/interrupted attempt preserved; use --retry-failed')
            if maximum is not None and completed >= maximum: break
            attempt = unit/f'attempt-{len(existing)+1:03d}'
            attempt.mkdir()
            script = attempt/'guest.sh'
            script.write_text(guest_script(job, plan['config']))
            argv = invocation(job, plan['config'], script, attempt/'run')
            write_json(attempt/'command.json', argv)
            started = time.time_ns()
            print(json.dumps(dict(stage='start', job=job['id'], attempt=str(attempt))), flush=True)
            with (attempt/'runner.log').open('w') as log:
                rc = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT).returncode
            try:
                errors = validate_run(attempt/'run', job)
            except (OSError, ValueError, KeyError) as error:
                errors = [str(error)]
            status = dict(status='passed' if rc == 0 and not errors else 'failed',
                          returncode=rc, errors=errors, started_ns=started, ended_ns=time.time_ns(),
                          job=job, plan_sha256=saved_hash)
            write_json(attempt/'status.json', status)
            print(json.dumps(status), flush=True)
            completed += 1
            if status['status'] != 'passed': return 2
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='action', required=True)
    p = sub.add_parser('plan')
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--targets', type=Path, default=ROOT/'migration/paper-targets.csv')
    p.add_argument('--threads', nargs='+', type=int)
    p.add_argument('--repetitions', type=int, default=5)
    p.add_argument('--systems', nargs='+', choices=['linux','adv','rw'], default=['linux','adv','rw'])
    p.add_argument('--purposes', nargs='+', choices=['main','breakdown','overhead'], default=['breakdown'])
    p.add_argument('--workloads', nargs='+', choices=WORKLOADS, default=WORKLOADS)
    p.add_argument('--jvm-launches', type=int, default=20)
    p = sub.add_parser('run')
    p.add_argument('directory', type=Path)
    p.add_argument('--execute', action='store_true', help='launch VMs; default prints pending plan only')
    p.add_argument('--max-runs', type=int)
    p.add_argument('--retry-failed', action='store_true')
    a = ap.parse_args()
    if a.action == 'plan':
        config = json.loads(a.config.read_text())
        plan = make_plan(config, a.threads or paper_threads(a.targets), a.purposes, a.repetitions,
                         a.systems, a.workloads, a.jvm_launches)
        a.output.mkdir(parents=True, exist_ok=False)
        write_json(a.output/'plan.json', plan)
        (a.output/'plan.sha256').write_text(digest(a.output/'plan.json')+'\n')
        print(json.dumps(dict(jobs=len(plan['jobs']), plan=str(a.output/'plan.json'))))
    elif a.execute:
        if a.max_runs is not None and a.max_runs < 1: ap.error('--max-runs must be positive')
        return execute(a.directory.resolve(), a.max_runs, a.retry_failed)
    else:
        plan = json.loads((a.directory/'plan.json').read_text())
        for job in plan['jobs']:
            print(json.dumps(dict(job=job, guest_script=guest_script(job, plan['config']),
                                  argv=invocation(job, plan['config'], Path('GUEST_SCRIPT'), Path('FRESH_OUTPUT')))))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
