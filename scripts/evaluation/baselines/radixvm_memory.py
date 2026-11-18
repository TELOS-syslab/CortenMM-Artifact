#!/usr/bin/env python3
"""Validate the prospective standalone RadixVM memory producer's raw records."""
import argparse
import json
from pathlib import Path
import re


def review(raw, workers, layout):
    if workers not in range(1, 129) or layout not in ('contiguous-balanced', 'contiguous-floor'):
        raise ValueError('Unsupported actual worker count/layout')
    configs = re.findall(r'RADIX_MEMORY_CONFIG workers=(\d+) bytes=(\d+) pages=(\d+) layout=(contiguous-balanced|contiguous-floor) address_policy=kernel-unused-area', raw)
    rows = re.findall(r'RADIX_MEMORY_WORKER worker=(\d+) tid=(\d+) requested_core=(\d+) affinity_result=(-?\d+)', raw)
    phases = re.findall(r'RADIX_MEMORY_PHASE phase=(BASELINE|READY) workers=(\d+) pt_pages=(\d+) pt_bytes=(\d+) aux_requested_bytes=(\d+)', raw)
    passes = re.findall(r'RADIX_MEMORY_PASS workers=(\d+) mapped_bytes=(\d+) touched_bytes=(\d+) base=(0x[0-9a-f]+) end=(0x[0-9a-f]+) offset_2m=(\d+) offset_1g=(\d+) spans_2m=(\d+) spans_1g=(\d+)', raw)
    touched = 16384 if layout == 'contiguous-balanced' else 16384 // workers * workers
    checks = {
        'no_failure_marker': not re.search(r'RADIX_MEMORY_FAIL|panic:|assertion failed|Abort\.', raw, re.I),
        'one_config': raw.count('RADIX_MEMORY_CONFIG') == len(configs) == 1 and configs[0] == (str(workers), '67108864', '16384', layout),
        'every_worker_prefix': raw.count('RADIX_MEMORY_WORKER') == len(rows) == workers,
        'every_worker_index': sorted(int(row[0]) for row in rows) == list(range(workers)),
        'unique_native_tids': len({int(row[1]) for row in rows}) == workers and all(int(row[1]) > 0 for row in rows),
        'all_requested_cores': sorted(int(row[2]) for row in rows) == list(range(workers)),
        'successful_native_affinity': all(int(row[0]) == int(row[2]) and int(row[3]) == 0 for row in rows),
        'two_ordered_phases': raw.count('RADIX_MEMORY_PHASE') == len(phases) == 2 and [row[0] for row in phases] == ['BASELINE', 'READY'],
        'phase_counts_units': all(int(row[1]) == workers and int(row[2]) > 0 and int(row[3]) == int(row[2])*4096 for row in phases),
        'one_complete_pass': raw.count('RADIX_MEMORY_PASS') == len(passes) == 1 and passes[0][:3] == (str(workers), '67108864', str(touched*4096)),
    }
    checks['canonical_unused_range'] = len(passes) == 1 and (0 < int(passes[0][3], 16) <= int(passes[0][4], 16) <= 0x7fffffffffff
        and int(passes[0][3], 16) % 4096 == 0 and int(passes[0][4], 16) - int(passes[0][3], 16) == 67108863)
    placement = None
    if len(passes) == 1:
        base, end = int(passes[0][3], 16), int(passes[0][4], 16)
        expected = [base % (1 << 21), base % (1 << 30), (end >> 21) - (base >> 21) + 1, (end >> 30) - (base >> 30) + 1]
        checks['alignment_and_virtual_span_counts'] = list(map(int, passes[0][5:])) == expected
        placement = dict(base=base, end=end, offset_2m=expected[0], offset_1g=expected[1],
                         virtual_spans_2m=expected[2], virtual_spans_1g=expected[3])
    else:
        checks['alignment_and_virtual_span_counts'] = False
    components = {row[0]: {'pt_bytes': int(row[3]), 'aux_requested_bytes': int(row[4]),
                           'rooted_requested_bytes': int(row[3]) + int(row[4]), 'aux_slot_bytes': None}
                  for row in phases}
    delta = {key: components['READY'][key] - components['BASELINE'][key]
             for key in ('pt_bytes', 'aux_requested_bytes', 'rooted_requested_bytes')} if set(components) == {'BASELINE', 'READY'} else None
    return {'schema_version': 1, 'status': 'source_records_validated' if all(checks.values()) else 'failed',
            'checks': checks, 'actual_workers': workers, 'layout': layout, 'mapped_bytes': 67108864,
            'touched_bytes': touched*4096, 'component_bytes': components, 'delta_component_bytes': delta,
            'address_policy': 'kernel-unused-area; actual numeric region retained in raw PASS',
            'actual_placement': placement,
            'paper_eligible': False, 'charged_auxiliary_bytes': None,
            'scope': 'per-vmap user PT pages including roots + requested active radix nodes/external descriptor storage',
            'qualification': 'Main executes read-only counters while all mutating workers are at held barriers; no external stopped-guest claim',
            'native_and_QMP_validation': 'required separately with exact source/build/protocol bindings'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('serial', type=Path)
    parser.add_argument('--workers', type=int, required=True)
    parser.add_argument('--layout', choices=('contiguous-balanced', 'contiguous-floor'), required=True)
    args = parser.parse_args()
    result = review(args.serial.read_text(errors='replace'), args.workers, args.layout)
    print(json.dumps(result, indent=2))
    return int(result['status'] != 'source_records_validated')


if __name__ == '__main__':
    raise SystemExit(main())
