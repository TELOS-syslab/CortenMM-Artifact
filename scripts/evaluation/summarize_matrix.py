#!/usr/bin/env python3
"""Summarize every matrix group while retaining failed and unmeasured trials."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import subprocess
import sys


def paper_system(entry):
    if entry['system'] in ('corten-base', 'corten-adv-dva'):
        return {'corten-base': 'adv-base', 'corten-adv-dva': 'adv-vpa'}[entry['system']]
    if entry['allocator'] is not None:
        return entry['system'] + '-' + entry['allocator']
    return entry['system']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('matrix', type=Path, help='matrix.json from run_matrix.py')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--purpose', choices=['diagnostic', 'evaluation'], default='diagnostic')
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text())
    args.output.mkdir(parents=True, exist_ok=False)
    groups = defaultdict(list)
    failed = []
    excluded_attempts = []
    for entry in matrix['entries']:
        family = 'micro_x86' if entry['family'] == 'micro' else entry['family']
        key = (family, paper_system(entry))
        groups[key]  # Retain groups that have no successful trials.
        # Schema 2 exposes only the complete successful script attempt in
        # output. Retain partial retry evidence without counting it as a trial.
        for attempt in entry.get('attempts', []):
            if attempt.get('status') != 'passed':
                excluded_attempts.append({'entry': entry.get('id'), 'repeat': entry['repeat'],
                                          'family': family, 'system': key[1], 'attempt': attempt,
                                          'reason': 'Incomplete/failed full script attempt; all guest results excluded'})
        manifests = sorted(Path(entry['output']).rglob('result.json')) if entry.get('output') else []
        if matrix.get('schema_version', 1) >= 2 and entry['status'] != 'passed':
            manifests = []
        for path in manifests:
            manifest = json.loads(path.read_text())
            if manifest.get('status') == 'passed' and manifest.get('guest_exit_code') == 0:
                groups[key].append(path.parent)
            else:
                failed.append({'manifest': str(path), 'status': manifest.get('status'),
                               'error': manifest.get('error'), 'guest_exit_code': manifest.get('guest_exit_code')})
    summaries = []
    statuses = Counter()
    errors = []
    for (family, system), runs in sorted(groups.items()):
        if not runs:
            errors.append({'family': family, 'system': system, 'error': 'No successful guest trials'})
            continue
        destination = args.output / f'{family}-{system}.json'
        command = [sys.executable, str(Path(__file__).with_name('summarize.py')),
                   '--family', family, '--system', system, '--output', str(destination),
                   '--purpose', args.purpose, *map(str, runs)]
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode:
            errors.append({'family': family, 'system': system, 'error': result.stderr, 'command': command})
            continue
        report = json.loads(destination.read_text())
        statuses.update(point['status'] for point in report['points'])
        summaries.append({'family': family, 'system': system, 'report': str(destination.resolve()),
                          'points': len(report['points']),
                          'unmeasured_reference_points': len(report['unmeasured_reference_points'])})
    output = {'schema_version': 1, 'purpose': args.purpose, 'matrix': str(args.matrix.resolve()),
              'matrix_scope': matrix['scope'], 'matrix_entry_statuses': dict(Counter(e['status'] for e in matrix['entries'])),
              'point_statuses': dict(statuses), 'summaries': summaries, 'failed_guest_trials': failed,
              'excluded_script_attempts': excluded_attempts,
              'summary_errors': errors,
              'acceptance': 'Numeric summaries only; full paper scope and comparability audit remain separate gates.'}
    (args.output / 'index.json').write_text(json.dumps(output, indent=2) + '\n')
    print(json.dumps({'point_statuses': dict(statuses), 'failed_guest_trials': len(failed),
                      'summary_errors': len(errors), 'output': str(args.output)}))
    return int(bool(errors or failed or any(e['status'] != 'passed' for e in matrix['entries'])))


if __name__ == '__main__':
    raise SystemExit(main())
