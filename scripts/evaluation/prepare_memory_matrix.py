#!/usr/bin/env python3
"""Prepare a reviewable matched-CPU memory matrix without running guests or builds."""
import argparse
import json
from pathlib import Path
import shlex


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--runtime-root', default='/artifact')
    ap.add_argument('--repeats', type=int, default=5)
    ap.add_argument('--grid', choices=('paper-union', 'dense-historical-linux'), default='paper-union')
    ap.add_argument('--systems', nargs='+', choices=('linux', 'adv', 'rw'), default=['linux', 'adv', 'rw'])
    ap.add_argument('--adv-iso', default='experiment_outputs/migration/memory-stage/accounting-build-v1/binaries/adv/asterinas-osdk-bin.iso')
    ap.add_argument('--rw-iso', default='experiment_outputs/migration/memory-stage/accounting-build-v1/binaries/rw/asterinas-osdk-bin.iso')
    args = ap.parse_args()
    if args.repeats < 1:
        ap.error('positive repeats required')
    root = Path(__file__).resolve().parents[2]
    data = json.loads((root / 'migration/paper-targets.json').read_text())['data']
    historical = {int(row['Threads']) for row in data['memory_raw_csv']['aster.csv']}
    dense = {int(row['Threads']) for row in data['memory_raw_csv']['linux.csv']}
    micro = {int(key) for key in next(iter(data['micro_x86']['linux'].values()))}
    threads = sorted(historical | micro) if args.grid == 'paper-union' else sorted(dense)
    if args.grid == 'dense-historical-linux' and args.systems != ['linux']:
        ap.error('Dense historical Linux supplement requires --systems linux')
    args.output.mkdir(parents=True, exist_ok=False)
    runtime = Path(args.runtime_root)
    relative_output = args.output.resolve().relative_to(root)
    commands, rows = [], []
    for system in args.systems:
        for count in threads:
            destination = runtime / relative_output / 'runs' / f'{system}-{count}'
            argv = ['python3', str(runtime / 'scripts/evaluation/run_memory_rss.py'),
                    '--system', system, '--workload', 'memory', '--cpus', str(count),
                    '--threads', str(count), '--memory-gib', str(max(64, count * 2)),
                    '--repeats', str(args.repeats), '--layouts', 'contiguous-floor', 'contiguous-balanced',
                    '--affinity', 'distinct', '--benchmark-disk', str(runtime / 'environment/output/bench_data-rebuilt.img'),
                    '--output', str(destination)]
            source = 'Linux preserved original bzImage'
            if system != 'linux':
                iso = Path(getattr(args, system + '_iso'))
                argv += ['--iso', str(iso if iso.is_absolute() else runtime / iso), '--accounting-feature', 'on']
                source = 'Immutable accounting-v1 diagnostic snapshot; predates lazy-unmap/aux changes; not final production identity'
            row = dict(system=system, cpus=count, threads=count, repeats=args.repeats,
                       historical_corten_memory_point=count in historical,
                       historical_linux_memory_point=count in dense,
                       paper_x86_scalability_point=count in micro,
                       source_binding=source, command=argv)
            rows.append(row)
            commands.append(shlex.join(argv))
    report = dict(schema_version=1, prepared_only=True, grid=args.grid, threads=threads,
                  vm_runs=len(rows), process_trials=len(rows) * args.repeats * 2,
                  scope='64 MiB synthetic mapping; floor historical page assignment and balanced corrected diagnostic; distinct guest CPU affinity; matched guest CPU count; absolute and baseline-subtracted metrics remain separate',
                  exclusions='Not total MM metadata or the prose Metis workload. Legacy code forced 384 workers and cannot establish matching historical actual thread counts. Diagnostic node layout includes tracking handles. A complete Linux dense 1–128 supplement is separate from the paper-union grid.',
                  runs=rows)
    (args.output / 'plan.json').write_text(json.dumps(report, indent=2) + '\n')
    (args.output / 'run-sequentially.sh').write_text('#!/bin/sh\n# Run only after exclusive VM/build/I/O coordination.\nset -eu\n' + '\n'.join(commands) + '\n')
    print(json.dumps(dict(prepared=True, output=str(args.output), vm_runs=len(rows), process_trials=report['process_trials'])))


if __name__ == '__main__':
    main()
