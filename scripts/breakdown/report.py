#!/usr/bin/env python3
"""Export fresh summaries as CSV and optional SVG; never import historical plots."""
import argparse
import csv
import html
import json
from pathlib import Path
from account import PHASES

COLORS = ['#5d8aa8', '#dd8452', '#55a868', '#c44e52', '#8172b3', '#937860',
          '#da8bc3', '#8c8c8c', '#ccb974', '#222222']


def report(paths, output):
    output.mkdir(parents=True, exist_ok=False)
    summaries = [json.loads(p.read_text()) for p in paths]
    with (output / 'phases.csv').open('w', newline='') as f:
        fields = ['run_id', 'workload_id', 'system', 'collector_kind', 'validity', 'phase',
                  'exclusive_cpu_ns', 'inclusive_cpu_ns', 'sample_count', 'sample_weight',
                  'fraction_active_cpu', 'estimated_fraction_active_cpu', 'invalid_reasons']
        writer = csv.DictWriter(f, fields)
        writer.writeheader()
        for s in summaries:
            for phase in s['phases']:
                row = {k: s.get(k) for k in fields}
                row.update(collector_kind=s['collector']['kind'], phase=phase['id'],
                           invalid_reasons='; '.join(s['invalid_reasons']))
                for key in fields:
                    if key in phase:
                        row[key] = phase[key]
                writer.writerow(row)
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1100" height="%d">' % (140 + 62 * len(summaries)),
           '<rect width="100%" height="100%" fill="white"/>',
           '<g font-family="sans-serif" font-size="12">',
           '<text x="15" y="20">Fresh breakdowns: exact CPU shares or estimated sample-weight shares (explicit per row)</text>']
    for row, s in enumerate(summaries):
        y = 52 + row * 62
        estimated = s['collector']['kind'] == 'perf_cpu_clock_samples'
        label = f"{s.get('system', '?')} / {s.get('workload_id', '?')} / {'estimated samples' if estimated else 'exact hook intervals'}"
        if estimated: label += f", n={s['accounting'].get('samples', '?')}"
        svg.append(f'<text x="15" y="{y}">{html.escape(label)}</text>')
        if s['validity'] != 'valid':
            svg.append(f'<text x="15" y="{y+20}" fill="#b00020">INVALID: {html.escape("; ".join(s["invalid_reasons"]))}</text>')
            continue
        key = 'estimated_fraction_active_cpu' if estimated else 'fraction_active_cpu'
        x = 15.0
        values = {p['id']: p.get(key) for p in s['phases']}
        if any(v is None for v in values.values()):
            continue
        if abs(sum(values.values()) - 1) > 1e-9:
            raise ValueError('phase fractions do not sum to one')
        for p, color in zip(PHASES, COLORS):
            width = values[p] * 1050
            svg.append(f'<rect x="{x}" y="{y+7}" width="{width}" height="20" fill="{color}"><title>{p}: {values[p]:.3%}</title></rect>')
            x += width
    y = 70 + 62 * len(summaries)
    for i, (p, color) in enumerate(zip(PHASES, COLORS)):
        x = 15 + (i % 5) * 210
        yy = y + (i // 5) * 24
        svg.append(f'<rect x="{x}" y="{yy}" width="12" height="12" fill="{color}"/><text x="{x+17}" y="{yy+11}">{p}</text>')
    svg.append('</g></svg>')
    (output / 'phases.svg').write_text('\n'.join(svg) + '\n')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('summaries', nargs='+', type=Path)
    ap.add_argument('--output', type=Path, required=True)
    a = ap.parse_args()
    report(a.summaries, a.output)
