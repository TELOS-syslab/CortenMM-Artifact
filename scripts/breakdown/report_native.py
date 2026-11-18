#!/usr/bin/env python3
"""Report native guest pairs, preserving sampling/exact distinctions and failures."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

from account import artifact
from report import report

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evaluation'))
from summarize import parse_measurements


def native_metrics(directory, workload):
    stdout = directory / 'workload.stdout'
    if not stdout.exists():
        return []
    text = stdout.read_text(errors='replace')
    # Native programs other than JVM do not print the shell wrapper markers.
    if '***TEST_START***' not in text:
        text = '***TEST_START***\n' + text + '\n***TEST_END***'
    family = workload.split('-')[0]
    return [dict(workload=name, threads=threads, metric=metric, unit=unit, value=value)
            for name, threads, metric, unit, value in parse_measurements(text, family)]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('runs', nargs='+', type=Path)
    ap.add_argument('--output', required=True, type=Path)
    a = ap.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    rows, summaries, failures = [], [], []
    for run in a.runs:
        vm = json.loads((run / 'vm/result.json').read_text())
        trials = sorted((run / 'recovered/native').glob('*/trial.json'))
        plan = run / 'recovered/native/batch-plan.json'
        if plan.exists():
            names = json.loads(plan.read_text())['workload_order']
            expected = set(json.loads(plan.read_text()).get('expected_trials',
                           [name + suffix for name in names for suffix in ('-off', '-on')]))
            missing = expected - {p.parent.name for p in trials}
            if missing:
                failures.append(dict(run=str(run), reason='planned trials missing', trials=sorted(missing)))
        if vm['status'] != 'passed' or not trials:
            failures.append(dict(run=str(run), reason='VM failed or no native trials recovered'))
        for trial_path in trials:
            trial = json.loads(trial_path.read_text())
            directory = trial_path.parent
            row = dict(run=str(run), trial=trial,
                       native_metrics=native_metrics(directory, trial['workload_id']),
                       vm_status=vm['status'], trial_artifact=artifact(trial_path, 'json'),
                       summary=None)
            if trial['exit_status']:
                failures.append(dict(run=str(run), trial=directory.name, reason='workload failed'))
            if trial['enabled']:
                source = (directory / 'summary.json' if trial['system'] == 'linux' else
                          run / 'parsed/native' / directory.name / 'summary.json')
                if not source.exists():
                    failures.append(dict(run=str(run), trial=directory.name, reason='profile summary missing'))
                else:
                    summary = json.loads(source.read_text())
                    summary['run_id'] = run.name + '/' + directory.name
                    summary['native_trial'] = trial
                    summary['vm_result'] = artifact(run / 'vm/result.json', 'json')
                    dest = a.output / f'{len(summaries):03d}-summary.json'
                    dest.write_text(json.dumps(summary, indent=2) + '\n')
                    summaries.append(dest)
                    row['summary'] = dict(path=str(dest), validity=summary['validity'],
                                          collector=summary['collector'], accounting=summary['accounting'])
                    if summary['validity'] != 'valid':
                        failures.append(dict(run=str(run), trial=directory.name,
                                             reason=summary['invalid_reasons']))
            rows.append(row)
    groups = defaultdict(list)
    for row in rows:
        trial = row['trial']
        groups[(trial['workload_id'], trial['threads'])].append(trial)
    comparability = []
    for (workload, threads), trials in sorted(groups.items()):
        input_sets = {json.dumps(t['input_sha256'], sort_keys=True) for t in trials}
        # Hashes include all selected batch executables; disagreement is exposed
        # conservatively even if an extra executable was not used by this trial.
        binary_sets = {json.dumps(t['binary_sha256'], sort_keys=True) for t in trials}
        comparability.append(dict(workload=workload, threads=threads,
                                  systems=sorted({t['system'] for t in trials}),
                                  matching_declared_input_hashes=len(input_sets) == 1,
                                  matching_batch_binary_hashes=len(binary_sets) == 1,
                                  comparison_limit='Matching hashes do not establish identical kernel, VM configuration, or timing conditions.'))
    result = dict(purpose='diagnostic', trials=rows, failures=failures,
                  comparability=comparability,
                  limits=['One fixed-order inactive/active pair per batch does not establish overhead or uncertainty.',
                          'Native benchmark timers and whole-command profile windows differ.',
                          'Corten scope includes the collector shell and its descendants; Linux sampling follows the workload and inherited descendants.',
                          'Outer enabled durations include collector setup, export and decoding.',
                          'Linux sample weights are estimated shares; exact phase nanoseconds remain null.',
                          'Corten times include instrumentation cost; no cost has been subtracted.'])
    (a.output / 'native-pairs.json').write_text(json.dumps(result, indent=2) + '\n')
    if summaries:
        report(summaries, a.output / 'phases')
    print(json.dumps(dict(trials=len(rows), profiles=len(summaries), failures=failures)))
    return 2 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
