#!/usr/bin/env python3
"""Summarize fresh memory/RSS records without assuming equivalence to historical CSVs."""
import argparse
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import re
import statistics


def stats(values):
    observed = [v for v in values if v is not None]
    return {'observed': len(observed), 'median': statistics.median(observed) if observed else None,
            'min': min(observed) if observed else None, 'max': max(observed) if observed else None}


def native_rate(path, workload):
    text = (path.parent / 'stdout').read_text(errors='replace')
    if workload.startswith('dedup-'):
        found = re.search(r'\[Result Summary\]\s*\d+,\s*(\d+(?:\.\d+)?)', text)
    elif workload.startswith('psearchy-'):
        found = re.search(r'total throughput:\s*(\d+(?:\.\d+)?)\s*jobs/hour', text)
    else:
        return None
    return float(found.group(1)) if found else None


def replication(items):
    counts = defaultdict(int)
    for item in items:
        identity = item.get('boot_run_id')
        if not identity or identity == 'legacy-unrecorded':
            path = Path(item['_path']).parent.parent
            identity = str(path.parent) if path.name == 'measurements' and (path.parent / 'config.json').is_file() else None
        if identity:
            counts[identity] += 1
    return dict(repeat_unit='process executions within guest boot; not independent VM trials',
                guest_boots=len(counts) if counts else None,
                process_repeats_per_boot=dict(counts))


@lru_cache(maxsize=None)
def vm_binding(directory):
    """Bind recovered observations to actual boot artifacts, not only uname."""
    result_path = directory / 'vm/result.json'
    invocation_path = directory / 'invocation.json'
    result = json.loads(result_path.read_text()) if result_path.is_file() else {}
    invocation = json.loads(invocation_path.read_text()) if invocation_path.is_file() else {}
    artifacts = result.get('artifacts', [])
    return (artifacts[0].get('sha256') if artifacts else None,
            tuple(row.get('sha256') for row in artifacts[1:]),
            invocation.get('cpus'), invocation.get('memory_gib'))


def summarize(root):
    memory, rss, failures = defaultdict(list), defaultdict(list), []
    for path in sorted(root.rglob('summary.json')):
        item = json.loads(path.read_text())
        item['_path'] = str(path)
        binding = vm_binding(path.parent.parent.parent.parent)
        if item.get('kind') == 'synthetic_mapping_metadata_barrier':
            if item.get('status') != 'passed':
                failures.append(item)
                continue
            key = (item.get('system_label', 'unspecified'), item['system']['release'], item['threads'], item.get('layout'), item.get('affinity_policy'), item['mapped_bytes'], item['probe_sha256'], item.get('nohugepage_advice_errno'), *binding)
            memory[key].append(item)
        elif 'workload_id' in item and 'sampling_enabled' in item:
            if item.get('exit_status') != 0 or item.get('timed_out'):
                failures.append(item)
                continue
            key = (item.get('system_label', item['system']['system'].lower()), item['system']['release'],
                   item['workload_id'], item['workload_threads'], item['requested_interval_ms'],
                   *binding,
                   'none' if not item['sampling_enabled'] else 'smaps' if item['smaps_rollup_enabled'] else 'status')
            item['native_jobs_per_hour'] = native_rate(path, item['workload_id'])
            rss[key].append(item)
    memory_rows = []
    for key, items in sorted(memory.items(), key=lambda pair: str(pair[0])):
        memory_rows.append(dict(zip(('system', 'release', 'threads', 'layout', 'affinity', 'mapped_bytes', 'probe_sha256', 'nohugepage_advice_errno', 'kernel_sha256', 'additional_boot_artifact_sha256', 'guest_cpus', 'guest_memory_gib'), key),
            trials=len(items), replication=replication(items), touched_bytes=stats([x.get('touched_bytes') for x in items]),
            vm_pte_baseline_bytes=stats([x['observations']['baseline']['status_bytes'].get('VmPTE') for x in items]),
            vm_pte_ready_bytes=stats([x['observations']['ready']['status_bytes'].get('VmPTE') for x in items]),
            vm_pte_delta_bytes=stats([x.get('delta_status_bytes', {}).get('VmPTE') for x in items]),
            smaps_rss_delta_bytes=stats([x.get('delta_smaps_rollup_bytes', {}).get('Rss') for x in items]),
            corten_live_tree_accounted_delta_bytes=stats([x.get('live_tree_accounted_delta_bytes') for x in items]),
            corten_live_tree_accounted_delta_fraction=stats([x.get('live_tree_accounted_delta_fraction') for x in items]),
            corten_live_tree_accounted_baseline_bytes=stats([x.get('live_tree_accounted_phase_bytes', {}).get('baseline') for x in items]),
            corten_live_tree_accounted_ready_bytes=stats([x.get('live_tree_accounted_phase_bytes', {}).get('ready') for x in items]),
            total_mm_metadata_bytes=None, total_metadata_within_one_percent=None,
            sources=[x['_path'] for x in items]))
    rss_rows = []
    for key, items in sorted(rss.items(), key=lambda pair: str(pair[0])):
        row = dict(zip(('system', 'release', 'workload_id', 'threads', 'interval_ms', 'kernel_sha256', 'additional_boot_artifact_sha256', 'guest_cpus', 'guest_memory_gib', 'sampling'), key), trials=len(items),
                   replication=replication(items),
                   sources=[x['_path'] for x in items])
        for metric in ('elapsed_seconds', 'native_jobs_per_hour', 'sampled_peak_sum_rss_bytes',
                       'sampled_peak_sum_smaps_rss_bytes', 'sampled_peak_sum_smaps_pss_bytes',
                       'sampled_peak_sum_pte_bytes', 'max_scan_ms', 'mean_actual_interval_ms',
                       'sampler_cpu_seconds', 'waited_process_maxrss_bytes', 'peak_observed_thread_count',
                       'samples', 'empty_samples', 'max_actual_interval_ms', 'total_scan_seconds'):
            row[metric] = stats([x.get(metric) for x in items])
        controls = rss.get(key[:-1] + ('none',), [])
        control_elapsed = stats([x['elapsed_seconds'] for x in controls])['median']
        control_rate = stats([x['native_jobs_per_hour'] for x in controls])['median']
        row['elapsed_ratio_to_unsampled_medians'] = row['elapsed_seconds']['median'] / control_elapsed if control_elapsed else None
        row['native_throughput_ratio_to_unsampled_medians'] = row['native_jobs_per_hour']['median'] / control_rate if control_rate and row['native_jobs_per_hour']['median'] else None
        rss_rows.append(row)
    accounting = []
    for config_path in sorted(root.rglob('config.json')):
        directory = config_path.parent / 'measurements'
        if not directory.is_dir():
            continue
        config = json.loads(config_path.read_text())
        if config.get('workload') not in ('memory', 'dedup', 'psearchy'):
            continue
        expected = config['repeats'] * len(config['threads']) * (len(config['layouts']) if config['workload'] == 'memory' else 2 * (3 if config['smaps'] else 2))
        summaries = [json.loads(path.read_text()) for path in directory.glob('*/summary.json')]
        passed = sum(item.get('status') == 'passed' if item.get('kind') == 'synthetic_mapping_metadata_barrier' else item.get('exit_status') == 0 and not item.get('timed_out') for item in summaries)
        started = sum(path.is_dir() for path in directory.iterdir())
        accounting.append(dict(config=str(config_path), expected_trials=expected,
                               completed_summary_records=len(summaries), passed=passed,
                               failed_summary_records=len(summaries) - passed,
                               started_without_summary=max(0, started - len(summaries)),
                               unstarted=max(0, expected - started),
                               complete=len(summaries) == expected and passed == expected))
    return {'schema_version': 2, 'memory': memory_rows, 'rss': rss_rows, 'failures': failures,
            'trial_accounting': accounting,
            'limitations': ['Synthetic 64 MiB mapping differs from paper prose 1.6 GB Metis.',
                'VmPTE does not establish total PT plus auxiliary allocator memory or the one-percent claim.',
                'Historical RSS producer, thread count, units and sample period are unrecorded; no direct point equivalence.',
                'RSS modes use separate process executions in one boot; order rotates across repeats. Processes within a boot are clustered, not independent VM trials.',
                'Elapsed times include process startup, exit polling and sampler work; native throughput ratios are retained when available.',
                'Fewer than five trials are diagnostic only; min/max describe observations, not confidence intervals.']}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('root', type=Path)
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    report = summarize(args.root)
    if not report['memory'] and not report['rss'] and not report['failures']:
        ap.error('No completed measurement records found; wait for guest shutdown and disk extraction')
    with args.output.open('x') as stream:
        stream.write(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'memory_groups': len(report['memory']), 'rss_groups': len(report['rss']), 'failures': len(report['failures'])}))
    return bool(report['failures'])


if __name__ == '__main__':
    raise SystemExit(main())
