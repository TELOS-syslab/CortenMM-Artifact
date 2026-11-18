#!/usr/bin/env python3
"""Launch memory or allocator-RSS trials via the shared isolated result-disk transport.

Run inside the QEMU PID namespace and serialize use of the benchmark VM slot.
This writes a fresh result directory and never updates the shared guest archive.
"""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--system', choices=('linux', 'adv', 'rw'), required=True)
    ap.add_argument('--workload', choices=('memory', 'dedup', 'psearchy'), required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--threads', type=int, nargs='+', default=[1, 8])
    ap.add_argument('--cpus', type=int, default=8)
    ap.add_argument('--repeats', type=int, default=5)
    ap.add_argument('--order-offset', type=int, default=0,
                    help='Rotate allocator/sampler order across independently booted one-repeat guests')
    ap.add_argument('--memory-gib', type=int, default=64)
    ap.add_argument('--bytes', type=int, default=64 * 1024 * 1024)
    ap.add_argument('--layouts', nargs='+', choices=('contiguous-floor', 'contiguous-balanced', 'strided'), default=['contiguous-floor', 'contiguous-balanced'])
    ap.add_argument('--affinity', choices=('distinct', 'none'), default='distinct')
    ap.add_argument('--interval-ms', type=float, default=20)
    ap.add_argument('--smaps', action='store_true')
    ap.add_argument('--full-descendants', action='store_true', help='Linux-only complete owned descendant lifetime with interruption cleanup')
    ap.add_argument('--runtime-context',type=Path,help='Opt-in RSS immutable image and explicit firmware context')
    ap.add_argument('--results-gib', type=int, default=2)
    ap.add_argument('--timeout', type=int, default=3600, help='Per process deadline')
    ap.add_argument('--vm-timeout', type=int, default=43200)
    ap.add_argument('--qmp-port', type=int, default=15371)
    ap.add_argument('--iso', type=Path)
    ap.add_argument('--accounting-feature', choices=('off', 'on', 'unknown'), default='unknown',
                    help='Declared feature state of the supplied Corten image; retain its build manifest')
    ap.add_argument('--archive', type=Path)
    ap.add_argument('--kernel', type=Path)
    ap.add_argument('--benchmark-disk', type=Path)
    ap.add_argument('--probe', type=Path, help='Precompiled static probe; otherwise compile with cc')
    ap.add_argument('--prepare-only', action='store_true', help='Prepare reviewable payload and invocation without launching a VM')
    args = ap.parse_args()
    if min(args.threads) < 1 or max(args.threads) > args.cpus or args.cpus > 384 or args.repeats < 1 or args.order_offset < 0:
        ap.error('Require 1 <= threads <= cpus <= 384 and positive repeats')
    if len(set(args.threads)) != len(args.threads) or len(set(args.layouts)) != len(args.layouts):
        ap.error('Thread counts and layouts must be unique')
    if args.bytes < 4096 or args.bytes % 4096 or args.memory_gib < 1 or args.timeout <= 0 or args.vm_timeout <= 0 or not math.isfinite(args.interval_ms) or args.interval_ms <= 0:
        ap.error('Require page-aligned positive bytes and positive memory, intervals and deadlines')
    if args.results_gib < 1 or (args.full_descendants and (args.system != 'linux' or args.workload == 'memory' or args.smaps)):
        ap.error('Full descendant mode requires Linux allocator RSS without smaps; results size must be positive')
    if args.full_descendants and args.runtime_context is None:
        ap.error('Full descendant VM mode requires --runtime-context')
    if args.workload != 'memory' and args.system != 'linux' and args.smaps:
        ap.error('Corten does not expose smaps_rollup; use status and unsampled modes')
    if args.workload != 'memory' and args.system != 'linux' and args.accounting_feature != 'off':
        ap.error('Corten allocator RSS requires --accounting-feature off to avoid diagnostic walks on status reads')
    if args.system != 'linux' and not args.iso:
        ap.error('--iso required for Corten')
    root = Path(__file__).resolve().parents[2]
    scripts = Path(__file__).resolve().parent
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    config = {key: value for key, value in vars(args).items() if not isinstance(value, Path)}
    config['boot_run_id'] = str(output)
    config['replication_unit'] = 'one guest boot per runner invocation; repeats are processes within this boot'
    (output / 'config.json').write_text(json.dumps(config, indent=2) + '\n')
    if args.full_descendants:
        from rss_owned_process import identity
        (output / 'root-runtime.json').write_text(json.dumps(identity(os.getpid()), indent=2) + '\n')
    guest = output / 'guest.sh'
    data_device = '/dev/vda' if args.system == 'linux' else '/dev/vdc'
    mount = f'mkdir -p /benchmark/bin/vm_scale_bench_data\nmountpoint -q /benchmark/bin/vm_scale_bench_data || mount -t ext2 {data_device} /benchmark/bin/vm_scale_bench_data\n' if args.workload != 'memory' else ''
    guest.write_text('#!/bin/sh\nset -eu\n' + mount + 'python3 /results/run_memory_rss_guest.py\n')
    argv = [sys.executable, str(root / 'scripts/breakdown/run_guest.py'), '--system', args.system,
            '--output', str(output / 'guest'), '--script', str(guest), '--skip-summary',
            '--cpus', str(args.cpus), '--memory-gib', str(args.memory_gib), '--qmp-port', str(args.qmp_port),
            '--timeout', str(args.vm_timeout), '--results-gib', str(args.results_gib)]
    if args.full_descendants:
        argv += ['--owned-linux-rss', '--root-owner-receipt', str(output / 'root-runtime.json'),
                 '--runtime-context',str(args.runtime_context.resolve())]
    payloads = [output / 'config.json', scripts / 'collect_memory.py', scripts / 'collect_rss.py', scripts / 'run_memory_rss_guest.py']
    if args.full_descendants:
        payloads.insert(3,scripts/'collect_rss_tree.py')
    if args.workload == 'memory':
        probe = args.probe
        if probe is None:
            probe = output / 'memory_probe'
            command = ['cc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-static', '-pthread', str(scripts / 'memory_probe.c'), '-o', str(probe)]
            (output / 'probe-build.json').write_text(json.dumps(command, indent=2) + '\n')
            subprocess.run(command, check=True)
        if probe.name != 'memory_probe':
            ap.error('Probe payload basename must be memory_probe')
        payloads.append(probe.resolve())
    for payload in payloads:
        argv += ['--payload-file', str(payload)]
    for name in ('iso', 'archive', 'kernel', 'benchmark_disk'):
        if (value := getattr(args, name)) is not None:
            argv += ['--' + name.replace('_', '-'), str(value.resolve())]
    (output / 'invocation.json').write_text(json.dumps(argv, indent=2) + '\n')
    print(json.dumps(dict(output=str(output), prepared=True, launch=not args.prepare_only)))
    return 0 if args.prepare_only else subprocess.run(argv).returncode


if __name__ == '__main__':
    raise SystemExit(main())
