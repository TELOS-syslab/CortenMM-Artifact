"""Standalone artifact previews of repeated file-workload observations."""
from collections import defaultdict
from pathlib import Path
from statistics import fmean, median
import csv
import math
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

SYSTEMS = {'linux': 'Linux', 'corten-adv': 'CortenMM ADV', 'corten-rw': 'CortenMM RW'}


BANDS = {
    'user': ('user',), 'unmap': ('munmap', 'madvise'),
    'other kernel': ('other_kernel', 'scheduler', 'interrupt'),
    'mprotect': ('mprotect',), 'mmap': ('mmap',), 'PF': ('page_fault',),
    'unknown': ('unknown',),
}
WIDTHS = (1, 4, 8, 16, 32)


def profiles(path, widths):
    cells = {(app, system, n): {} for app in ('apache', 'leveldb')
             for system in ('linux', 'corten-adv') for n in widths}
    with path.open(newline='') as stream:
        for row in csv.DictReader(stream):
            key = row['workload'], row['system'], int(row['workers'])
            boot = int(row['repeat'])
            values = [sum(int(row[name]) for name in names) for names in BANDS.values()]
            if (key not in cells or boot not in range(1, 6) or boot in cells[key]
                    or min(values) < 0 or not sum(values)):
                raise ValueError(row)
            cells[key][boot] = [v / sum(values) for v in values]
    if any(len(boots) != 5 for boots in cells.values()):
        raise ValueError('Expected five profile boots per cell')
    return {key: list(map(fmean, zip(*boots.values()))) for key, boots in cells.items()}


def render(source, output):
    output.mkdir(parents=True, exist_ok=True)
    samples = defaultdict(dict)
    cpu_path = source / 'file-cpu-weights.csv'
    with (source/'file-rates.csv').open(newline='') as stream:
        wide = any(int(row['workers']) > 32 or row['system'] == 'corten-base' for row in csv.DictReader(stream))
    widths = (1, 2, 4, 8, 16, 32, 64, 128, 192, 256, 320, 384) if wide else WIDTHS
    systems = SYSTEMS.copy()
    if wide:
        systems.update({'corten-adv-vpa': 'ADV +vpa', 'corten-base': 'ADV base'})
    cpu = profiles(cpu_path, widths) if cpu_path.exists() else None
    if cpu and (source / 'http-transport.txt').read_text().strip() != 'unix':
        raise ValueError('The profile series requires Unix-stream throughput')
    for table in (('rates',) if cpu else ('rates', 'mapping')):
        with (source/f'file-{table}.csv').open(newline='') as stream:
            for row in csv.DictReader(stream):
                app, system = row['workload'], row['system']
                n, boot = int(row['workers']), int(row['repeat'])
                if table == 'rates':
                    metrics = {'Throughput': float(row['rate'])}
                else:
                    metrics = {'mmap': int(row['map_ns']) / int(row['file_maps']) / 1000,
                               'munmap': int(row['unmap_ns']) / int(row['unmaps']) / 1000}
                for metric, value in metrics.items():
                    cell = samples[app, system, n, metric]
                    if boot in cell or boot not in range(1,6) or not math.isfinite(value) or value <= 0:
                        raise ValueError(row)
                    cell[boot] = value
    for app, unit in [('apache','requests/s'), ('leveldb','lookups/s')]:
        fig, axes = plt.subplots(1, 3, figsize=(12, 4), layout='constrained')
        if cpu:
            for ax, system in zip(axes[1:], ('linux', 'corten-adv')):
                groups = [cpu[app, system, n] for n in widths]
                ax.stackplot(range(len(widths)), *zip(*groups), labels=list(BANDS))
                ax.set_xticks(range(len(widths)), widths, rotation=90)
                ax.set_ylim(0, 1)
                ax.set_xlabel('Worker threads')
                ax.set_title(SYSTEMS[system])
                ax.yaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1))
            axes[1].set_ylabel('Profiled CPU share')
            axes[2].legend(loc='upper left', bbox_to_anchor=(1, 1))
        for ax, metric in zip(axes, ['Throughput'] if cpu else ['Throughput','mmap','munmap']):
            counts = widths if metric == 'Throughput' else [1,32]
            for system, label in systems.items():
                groups = [list(samples[app,system,n,metric].values()) for n in counts]
                if any(len(group) != 5 for group in groups):
                    raise ValueError(f'Incomplete {app} {system} {metric}')
                line, = ax.plot(range(len(counts)), list(map(median, groups)), 'o-', label=label)
                for n, values in enumerate(groups):
                    ax.scatter([n]*5, values, s=12, alpha=.4, color=line.get_color())
            ax.set_xticks(range(len(counts)), counts, rotation=90)
            ax.set_xlabel('Worker threads')
            ax.set_ylabel(unit if metric == 'Throughput' else 'Elapsed µs/call')
            ax.set_title(metric)
            ax.grid(alpha=.2)
            ax.set_ylim(bottom=0)
        axes[0].legend()
        fig.suptitle(f'{app} — throughput and CPU shares' if cpu else f'{app} — medians and individual boots')
        fig.savefig(output/f'{app}.pdf')
        plt.close(fig)


if __name__ == '__main__':
    render(*map(Path,sys.argv[1:]))
