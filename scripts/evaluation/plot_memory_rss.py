#!/usr/bin/env python3
"""Export standalone diagnostic memory/RSS figures; never substitute missing metrics with zero."""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import platform

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np

COLORS = {'none': '#666666', 'status': '#0072B2', 'smaps': '#D55E00'}
FOOTER = 'Diagnostic: n counts process runs clustered within guest boots; median and observed min/max, not confidence intervals. Historical scope is incompatible or unknown.'


def errors(stat, scale=1):
    mid = stat.get('median')
    if mid is None:
        return None
    return mid / scale, [[(mid - stat['min']) / scale], [(stat['max'] - mid) / scale]]


def save(fig, output, name):
    fig.text(.5, .015, FOOTER, ha='center', va='bottom', fontsize=7, wrap=True)
    fig.tight_layout(rect=(0, .055, 1, .95))
    for suffix in ('pdf', 'png'):
        fig.savefig(output / f'{name}.{suffix}', dpi=180)
    plt.close(fig)


def memory_plot(rows, output):
    fig, axes = plt.subplots(1, 2, figsize=(13, 6))
    fig.suptitle('Synthetic mapping metadata: absolute parked-process totals versus mapping increments')
    specifications = [('Linux page tables only (VMA heap excluded)', 'vm_pte_',
                       ['baseline_bytes', 'ready_bytes', 'delta_bytes']),
                      ('Corten rooted diagnostic subtotal (not total MM metadata)', 'corten_live_tree_accounted_',
                       ['baseline_bytes', 'ready_bytes', 'delta_bytes'])]
    for axis, (title, prefix, metrics) in zip(axes, specifications):
        groups = defaultdict(list)
        for row in rows:
            if any(row.get(prefix + key, {}).get('median') is not None for key in metrics):
                key = (row['system'], row['release'], row['layout'], row['mapped_bytes'], row.get('probe_sha256'), row.get('kernel_sha256'), tuple(row.get('additional_boot_artifact_sha256', [])))
                groups[key].append(row)
        plotted = False
        for number, (key, values) in enumerate(sorted(groups.items(), key=str)):
            values.sort(key=lambda row: row['threads'])
            for suffix, style in zip(metrics, ('--', '-', ':')):
                selected = [row for row in values if row.get(prefix + suffix, {}).get('median') is not None]
                if not selected:
                    continue
                counts = sorted({row['trials'] for row in selected})
                source = f' {key[5][:8]}' if key[5] else ''
                label = f'{key[0]}{source} {key[2].removeprefix("contiguous-")} {suffix.removesuffix("_bytes")}; n={"/".join(map(str, counts))}'
                x = [row['threads'] for row in selected]
                y = [row[prefix + suffix]['median'] / 1024 for row in selected]
                lower = [(row[prefix + suffix]['median'] - row[prefix + suffix]['min']) / 1024 for row in selected]
                upper = [(row[prefix + suffix]['max'] - row[prefix + suffix]['median']) / 1024 for row in selected]
                axis.errorbar(x, y, yerr=[lower, upper], marker='o', markersize=3, linestyle=style,
                              color=plt.cm.tab10(number % 10), capsize=2, label=label)
                plotted = True
        axis.set_title(title, fontsize=10)
        if plotted:
            axis.set_xlabel('Requested workers (guest CPU envelope recorded in raw run)')
            axis.set_ylabel('KiB')
            axis.legend(fontsize=7, loc='upper center', bbox_to_anchor=(.5, -.23), ncol=2, frameon=False)
            axis.grid(alpha=.2)
        else:
            axis.text(.5, .5, 'No supported completed observations\nUnavailable is not zero', ha='center', va='center', transform=axis.transAxes)
            axis.set_axis_off()
    save(fig, output, 'memory-metadata')


def rss_plots(rows, output):
    panels = defaultdict(list)
    for row in rows:
        workload, allocator = row['workload_id'].rsplit('-', 1)
        if allocator not in ('pt', 'tc'):
            continue
        panels[(row.get('system', 'unspecified'), row.get('release', 'unspecified'), workload, row['threads'], row.get('interval_ms'), row.get('kernel_sha256'), tuple(row.get('additional_boot_artifact_sha256', [])), row.get('guest_cpus'), row.get('guest_memory_gib'))].append(row)
    if not panels:
        return
    panels = sorted(panels.items(), key=str)
    for kind in ('rss-peaks', 'sampler-throughput'):
        fig, axes = plt.subplots(1, len(panels), figsize=(max(6, 5 * len(panels)), 4.8), squeeze=False)
        fig.suptitle('Allocator RSS sampled peaks' if kind == 'rss-peaks' else 'Native workload throughput under sampling / unsampled median')
        for axis, (key, values) in zip(axes[0], panels):
            indexed = {(row['workload_id'].rsplit('-', 1)[1], row['sampling']): row for row in values}
            modes = ['status', 'smaps'] if kind == 'rss-peaks' else ['none', 'status', 'smaps']
            width = .75 / len(modes)
            plotted = False
            for mode_index, mode in enumerate(modes):
                label_added = False
                for allocator_index, allocator in enumerate(('pt', 'tc')):
                    row = indexed.get((allocator, mode))
                    position = allocator_index + (mode_index - (len(modes) - 1) / 2) * width
                    if row is None:
                        continue
                    if kind == 'rss-peaks':
                        metric = 'sampled_peak_sum_smaps_rss_bytes' if mode == 'smaps' else 'sampled_peak_sum_rss_bytes'
                        point = errors(row.get(metric, {}), 1024 ** 3)
                    else:
                        control = indexed.get((allocator, 'none'), {}).get('native_jobs_per_hour', {}).get('median')
                        point = errors(row.get('native_jobs_per_hour', {}), control) if control else None
                    if point is None:
                        continue
                    height, error = point
                    axis.bar(position, height, width=width * .9, color=COLORS[mode], label=mode if not label_added else None,
                             yerr=error, capsize=3)
                    label_added = True
                    plotted = True
                    axis.annotate(f'n={row["trials"]}', (position, height + error[1][0]), xytext=(0, 4), textcoords='offset points', ha='center', fontsize=8)
            axis.set_xticks([0, 1], ['ptmalloc', 'tcmalloc'])
            source = f'; image={key[5][:8]}' if key[5] else ''
            axis.set_title(f'{key[0]} {key[2]}, requested workers={key[3]}\n{key[1]}; requested period={key[4]} ms{source}', fontsize=9)
            axis.set_ylabel('Peak summed process RSS (GiB)' if kind == 'rss-peaks' else 'Native jobs/hour ratio')
            axis.grid(axis='y', alpha=.2)
            axis.set_axisbelow(True)
            axis.set_ylim(bottom=0)
            axis.margins(y=.2)
            if kind == 'sampler-throughput':
                axis.axhline(1, color='black', linestyle=':', linewidth=.8)
            if plotted:
                axis.legend(fontsize=8)
            else:
                axis.text(.5, .5, 'No supported observations\nUnavailable is not zero', ha='center', transform=axis.transAxes)
        if kind == 'rss-peaks':
            fig.text(.5, .055, 'Shared pages count per process. Smaps uses page-walk RSS; unsampled trials have no sampled peak.', ha='center', fontsize=7)
        save(fig, output, kind)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('summaries', type=Path, nargs='+')
    ap.add_argument('--output', type=Path, required=True)
    args = ap.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    memory, rss, inputs = [], [], []
    for path in args.summaries:
        data = path.read_bytes()
        report = json.loads(data)
        memory.extend(report.get('memory', []))
        rss.extend(report.get('rss', []))
        inputs.append({'path': str(path), 'sha256': hashlib.sha256(data).hexdigest()})
    if not memory and not rss:
        ap.error('No observations to plot')
    memory_plot(memory, args.output)
    rss_plots(rss, args.output)
    artifacts = [{'path': str(path.name), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()} for path in sorted(args.output.iterdir())]
    (args.output / 'manifest.json').write_text(json.dumps({'inputs': inputs, 'artifacts': artifacts,
        'python': platform.python_version(), 'matplotlib': matplotlib.__version__, 'numpy': np.__version__,
        'scope': FOOTER, 'unsupported_fields': 'omitted/annotated, never zero'}, indent=2) + '\n')


if __name__ == '__main__':
    main()
