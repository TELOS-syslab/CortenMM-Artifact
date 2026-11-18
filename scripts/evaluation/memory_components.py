#!/usr/bin/env python3
"""Normalize verified phase components without mixing requested and slot bytes.

These pure adapters do not certify native exits, input identities, protocol or
matrix completeness. Outer frozen-ledger validation is required separately.
"""
from linux_mm_snapshot import decode


def components(pt, requested, slots):
    if type(pt) is not int or pt <= 0 or pt % 4096:
        raise ValueError('Require actual rooted PT page storage')
    if type(requested) is not int or requested < 0:
        raise ValueError('Invalid requested auxiliary storage')
    if slots is not None and (type(slots) is not int or slots < requested):
        raise ValueError('Invalid/undersized live slot charge')
    return {'pt_bytes': pt, 'aux_requested_bytes': requested, 'aux_slot_bytes': slots,
            'rooted_requested_bytes': pt + requested,
            'rooted_slot_bytes': None if slots is None else pt + slots}


def linux_phase(observation):
    if observation.get('status') != 'read_only_collection_passed' or observation.get('repeat_identical') is not True:
        raise ValueError('Require stable read-only Linux phase observation')
    snapshot = observation['snapshot']
    result = decode(snapshot)
    root = snapshot.get('pgd_allocation_bytes')
    if type(root) is not int or root < 4096 or root % 4096:
        raise ValueError('Linux absolute rooted subtotal needs the proved PGD allocation')
    # Existing rooted_pt_plus_aux_bytes is a SLOT total; never relabel it as
    # requested. Sum actual compiled requested types explicitly instead.
    return components(result['vm_pte_bytes'] + root, sum(result['requested_type_bytes'].values()),
                      result['reachable_aux_slot_bytes'])


def corten_phase(observation, phase):
    if observation.get('status') != 'passed':
        raise ValueError('Require successful prospective Corten observation')
    values = observation['component_bytes'][phase]
    result = components(values['pt_bytes'], values['aux_requested_bytes'], values['aux_slot_bytes'])
    if any(result[key] != values[key] for key in result):
        raise ValueError('Corten component sums disagree')
    return result


def radix_phase(observation, phase):
    if observation.get('status') != 'source_records_validated' or not all(observation['checks'].values()):
        raise ValueError('Require complete Radix source records; native validation remains external')
    values = observation['component_bytes'][phase]
    if values.get('aux_slot_bytes') is not None or observation.get('charged_auxiliary_bytes') is not None:
        raise ValueError('Radix aggregate cannot assert unknown slot charges')
    return components(values['pt_bytes'], values['aux_requested_bytes'], None)
