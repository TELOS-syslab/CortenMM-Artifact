#!/usr/bin/env python3
"""Summarize native matrix repeats; keep JVM launches clustered by VM boot."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics

from report_native import native_metrics
from summarize import interval


def estimate(values, minimum=5):
    return dict(independent_boots=len(values), median=statistics.median(values),
                minimum=min(values), maximum=max(values),
                median_ci95=interval(values) if len(values) >= minimum else None)


def summarize(directory):
    plan = json.loads((directory/'plan.json').read_text())
    points, phase_groups, pairs = defaultdict(list), defaultdict(list), defaultdict(dict)
    failures, pending, artifacts = [], [], []
    for job in plan['jobs']:
        attempts = sorted((directory/'jobs'/job['id']).glob('attempt-*'))
        for attempt in attempts:
            status_file = attempt/'status.json'
            if not status_file.exists():
                failures.append(dict(job=job['id'], attempt=str(attempt), reason='interrupted or running'))
            elif json.loads(status_file.read_text())['status'] != 'passed':
                failures.append(dict(job=job['id'], attempt=str(attempt), status=json.loads(status_file.read_text())))
        if not attempts or not (attempts[-1]/'status.json').exists():
            pending.append(job['id']); continue
        attempt = attempts[-1]
        status = json.loads((attempt/'status.json').read_text())
        if status['status'] != 'passed': pending.append(job['id']); continue
        run = attempt/'run'
        artifacts.append(dict(job=job, run=str(run), status=status,
                              batch_plan=json.loads((run/'recovered/native/batch-plan.json').read_text()),
                              batch_plan_path=str(run/'recovered/native/batch-plan.json'),
                              trial_records=[str(p) for p in sorted((run/'recovered/native').glob('*/trial.json'))],
                              command=str(attempt/'command.json'), status_path=str(attempt/'status.json'),
                              invocation=str(run/'invocation.json'), vm_result=str(run/'vm/result.json')))
        batch_plan=json.loads((run/'recovered/native/batch-plan.json').read_text())
        metrics, profiles = defaultdict(list), defaultdict(list)
        for trial_path in sorted((run/'recovered/native').glob('*/trial.json')):
            trial = json.loads(trial_path.read_text())
            for metric in native_metrics(trial_path.parent, trial['workload_id']):
                key = (job['purpose'], job['system'], trial['workload_id'], job['threads'],
                       job['collector_state'], metric['metric'], metric['unit'])
                metrics[key].append(metric['value'])
            if not trial['enabled']: continue
            path = trial_path.parent/'summary.json' if job['system'] == 'linux' else run/'parsed/native'/trial_path.parent.name/'summary.json'
            summary = json.loads(path.read_text())
            profiles[trial['workload_id']].append((str(path), summary))
        for key, values in metrics.items():
            value = statistics.mean(values)
            points[key].append(dict(run=str(run), repetition=job['repetition'], value=value, launch_values=values))
            if job['purpose'] == 'overhead':
                pair_key = (job['system'], key[2], job['threads'], key[5], key[6], job['repetition'])
                pairs[pair_key][job['collector_state']] = value
        for workload, windows in profiles.items():
            kind = windows[0][1]['collector']['kind']
            linux = job['system'] == 'linux'
            counts, weights = defaultdict(int), defaultdict(int)
            launch_estimates=[]
            for path, summary in windows:
                launch_estimates.append(dict(path=path,validity=summary['validity'],
                    sample_count=summary['accounting'].get('samples'),
                    phase_shares={p['id']:p.get('estimated_fraction_active_cpu') if linux else p.get('fraction_active_cpu')
                                  for p in summary['phases']}))
                for phase in summary['phases']:
                    counts[phase['id']] += phase.get('sample_count') or 0
                    weights[phase['id']] += (phase['sample_weight'] if linux else phase['exclusive_cpu_ns']) or 0
            total = sum(weights.values())
            phase_groups[(job['system'], workload, job['threads'], job['purpose'], kind)].append(
                dict(run=str(run), repetition=job['repetition'], windows=[p for p,_ in windows],
                     sample_count=sum(counts.values()) if linux else None,
                     launch_estimates=launch_estimates,
                     adaptive_jvm=batch_plan.get('adaptive_jvm') if workload=='jvm' else None,
                     within_boot_phase_variance={phase:statistics.variance(values) if len(values)>1 else None
                         for phase in weights
                         for values in [[w['phase_shares'][phase] for w in launch_estimates if w['phase_shares'][phase] is not None]]},
                     phase_counts=dict(counts) if linux else None,
                     phase_shares={p:v/total if total else None for p,v in weights.items()},
                     exact_linux_phase_ns=None,
                     aggregation='Sum period weights within this boot; keep each whole-launch window' if linux else
                                 'Sum exact instrumented exclusive CPU intervals within this boot'))
    timing = [dict(purpose=k[0], system=k[1], workload=k[2], threads=k[3], collector_state=k[4],
                   metric=k[5], unit=k[6], boots=rows, **estimate([r['value'] for r in rows]))
              for k,rows in sorted(points.items())]
    phases=[]
    for key, boots in sorted(phase_groups.items()):
        phase_ids = sorted(boots[0]['phase_shares'])
        shares={phase:estimate([b['phase_shares'][phase] for b in boots if b['phase_shares'][phase] is not None])
                for phase in phase_ids if any(b['phase_shares'][phase] is not None for b in boots)}
        phases.append(dict(system=key[0],workload=key[1],threads=key[2],purpose=key[3],collector=key[4],
                           boots=boots,phase_share_estimates=shares,
                           sample_count=sum(b['sample_count'] or 0 for b in boots) if key[0]=='linux' else None,
                           stability='Inspect between-boot intervals, sample counts and unknown shares; no IID sample assumption',
                           exact_linux_phase_ns=None))
    ratios=defaultdict(list)
    incomplete=[]
    for key, controls in sorted(pairs.items()):
        required=['disabled','active'] if key[0]=='linux' else ['disabled','inactive','active']
        if any(c not in controls for c in required):
            incomplete.append(dict(key=key,controls=list(controls))); continue
        comparisons=[('active','disabled')] if key[0]=='linux' else [('inactive','disabled'),('active','inactive'),('active','disabled')]
        for numerator,denominator in comparisons:
            # Convert throughput to fixed-work elapsed ratio; latency already is elapsed.
            ratio=controls[numerator]/controls[denominator]
            if key[3]=='throughput': ratio=1/ratio
            ratios[key[:5]+(numerator,denominator)].append(dict(repetition=key[5],elapsed_ratio=ratio))
    overhead=[dict(system=k[0],workload=k[1],threads=k[2],metric=k[3],unit=k[4],
                   numerator=k[5],denominator=k[6],paired_repetitions=v,
                   elapsed_ratio=estimate([r['elapsed_ratio'] for r in v])) for k,v in sorted(ratios.items())]
    return dict(schema_version=1,plan=str(directory/'plan.json'),
                plan_schema_version=plan.get('schema_version', 1),
                vm_validation=('Schema-v2 executor requires workload success, expected launcher exit and no shutdown timeout; host release is separate'
                    if plan.get('schema_version') == 2 else
                    'Historical executor validation; passed status does not establish clean VM termination'),
                environment=plan['config']['environment_label'],artifacts=plan['artifacts'],provenance=plan['config']['provenance'],
                native_timing=timing,phases=phases,overhead=overhead,incomplete_overhead=incomplete,
                failed_attempts=failures,pending_jobs=pending,completed_boots=artifacts,
                limits=['All native timings are original program metrics; no corrections or outer collector timing ratios.',
                        'Five independent boots are required for reported bootstrap median intervals; within-boot JVM launches are clustered.',
                        'Linux phase estimates pool distinct whole-process windows within each boot, not native thread-creation intervals.',
                        'No inference of exact Linux phase ns, negligible overhead, clock calibration, or paper parity.',
                        'Comparability requires matching kernel/source/build, input and binary hashes plus idle-host and clock evidence.'])


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('directory',type=Path)
    ap.add_argument('--output',type=Path,required=True)
    a=ap.parse_args()
    result=summarize(a.directory)
    with a.output.open('x') as stream: json.dump(result,stream,indent=2);stream.write('\n')
    print(json.dumps(dict(completed_boots=len(result['completed_boots']),pending_jobs=len(result['pending_jobs']),
                          failed_attempts=len(result['failed_attempts']))))


if __name__=='__main__':main()
