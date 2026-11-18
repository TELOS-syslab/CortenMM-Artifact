#!/usr/bin/env python3
"""Validate a prototype typed, process-rooted Linux MM inventory.

This is a decoder/protocol prototype, NOT a working guest collector. It never
reads /proc, attaches GDB, guesses type sizes, or produces paper-eligible data.
The future read-only collector must supply source-verified active Maple edges,
DWARF sizes, and the actual allocating kmem_cache.size for every object type.
"""
import argparse
import json
from collections import Counter
from pathlib import Path

LINUX_SOURCE_SHA256 = '259afa59d73d676bec2ae89beacd949e08d54d3f70a7f8b0a742315095751abb'
TYPES = {'vm_area_struct', 'maple_node', 'anon_vma', 'anon_vma_chain', 'vma_lock'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, name, minimum=0):
    require(type(value) is int and value >= minimum, 'invalid ' + name)
    return value


def maple_active_ranges(kind, pivots, slots, metadata_end, lower, upper):
    """Pinned ma_data_end() plus inclusive-pivot ranges, no inactive-slot scan.

    Array bounds come from the compiled type. Dense nodes are not supported in
    this VMA observer; refuse them instead of inventing range semantics.
    """
    require(kind in ('leaf_64', 'range_64', 'arange_64'), 'unsupported live Maple type')
    require(len(slots) == len(pivots) + 1 and pivots, 'invalid Maple array geometry')
    require(0 <= lower <= upper < (1 << 64), 'invalid Maple parent range')
    if kind == 'arange_64' or pivots[-1] == 0:
        end = metadata_end
    elif pivots[-1] == upper:
        end = len(pivots) - 1
    else:
        end = len(pivots)
    require(type(end) is int and 0 <= end < len(slots), 'invalid active Maple extent')
    result, first = [], lower
    for index in range(end + 1):
        last = pivots[index] if index < end else upper
        require(first <= last <= upper, 'invalid Maple pivot ordering/range')
        result.append((first, last, slots[index]))
        first = last + 1
    return result


def decode(snapshot):
    """Check closure/count/type/cache invariants; raw edge collection is unproven."""
    require(snapshot.get('schema_version') == 1, 'unsupported schema')
    require(snapshot.get('linux_version') == '6.13.8', 'wrong Linux source version')
    require(snapshot.get('source_archive_sha256') == LINUX_SOURCE_SHA256, 'wrong source identity')
    require(snapshot.get('phase') in ('BASELINE', 'READY'), 'invalid phase')
    require(snapshot.get('all_vcpus_stopped') is True, 'guest must be stopped')
    mm = integer(snapshot['mm'], 'mm address', 1)
    integer(snapshot['pid'], 'pid', 1)
    integer(snapshot['start_ticks'], 'start_ticks', 1)
    map_count = integer(snapshot['map_count'], 'map_count')
    pte = integer(snapshot['pgtables_bytes'], 'pgtables_bytes')
    require(pte % 4096 == 0, 'non-base-page page table accounting')
    require(pte == snapshot['proc_vm_pte_bytes'], 'VmPTE and mm.pgtables_bytes differ')
    root_bytes = snapshot.get('pgd_allocation_bytes')
    if root_bytes is not None:
        integer(root_bytes, 'pgd allocation bytes', 4096)
        require(root_bytes % 4096 == 0, 'invalid PGD allocation charge')
    caches = snapshot['types']
    for kind, info in caches.items():
        require(kind in TYPES, 'unknown cache type')
        size = integer(info['sizeof'], 'DWARF sizeof', 1)
        integer(info['cache_address'], 'cache address', 1)
        requested = integer(info['object_size'], 'cache object_size', 1)
        charged = integer(info['slot_size'], 'cache size', 1)
        require(size <= requested <= charged, 'cache smaller than compiled object')
        require(info.get('allocation_source') and info.get('cache_symbol'), 'missing allocation source/cache binding')
    objects = {}
    for obj in snapshot['objects']:
        address = integer(obj['address'], 'object address', 1)
        require(address not in objects, 'duplicate object address')
        require(obj['type'] in TYPES and obj['type'] in caches, 'unknown/unbound object type')
        objects[address] = obj

    def get(address, kind):
        require(address in objects, 'missing referenced object')
        obj = objects[address]
        require(obj['type'] == kind, 'reference type mismatch')
        return obj

    reached, vmas, active_maple = set(), set(), set()

    def maple(address):
        if not address:
            return
        require(address not in active_maple, 'Maple cycle')
        require(address not in reached, 'multiply-parented Maple node')
        node = objects.get(address)
        require(node is not None, 'missing Maple entry')
        if node['type'] == 'vm_area_struct':
            vmas.add(address)
            return
        get(address, 'maple_node')
        active_maple.add(address)
        reached.add(address)
        kind = node['node_type']
        require(kind in ('dense', 'leaf_64', 'range_64', 'arange_64'), 'unsupported Maple node type')
        require(node.get('active_extent_source'), 'missing active-slot extent proof')
        for child in node['active_references']:
            if not child:
                continue
            expected = 'vm_area_struct' if kind in ('dense', 'leaf_64') else 'maple_node'
            get(child, expected)
            maple(child)
        active_maple.remove(address)

    maple(snapshot['maple_root'])
    require(len(vmas) == map_count, 'VMA count differs from mm.map_count')
    ranges, anon_seeds = [], set()
    lock_enabled = snapshot.get('per_vma_lock_enabled')
    require(type(lock_enabled) is bool, 'missing compiled per-VMA-lock configuration')
    for address in vmas:
        vma = get(address, 'vm_area_struct')
        require(vma['vm_mm'] == mm, 'VMA belongs to a different mm')
        start = integer(vma['vm_start'], 'vm_start')
        end = integer(vma['vm_end'], 'vm_end', 1)
        require(start < end <= snapshot['task_size'], 'invalid user VMA range')
        ranges.append((start, end))
        reached.add(address)
        for chain_address in vma['anon_chains']:
            chain = get(chain_address, 'anon_vma_chain')
            require(chain_address not in reached, 'duplicate anon_vma_chain')
            require(chain['vma'] == address, 'anon chain has wrong VMA owner')
            reached.add(chain_address)
            anon_seeds.add(chain['anon_vma'])
        if vma['anon_vma']:
            anon_seeds.add(vma['anon_vma'])
        if lock_enabled:
            lock = vma['vma_lock']
            get(lock, 'vma_lock')
            require(lock not in reached, 'shared per-VMA lock')
            reached.add(lock)
        else:
            require(vma.get('vma_lock') is None, 'unexpected per-VMA lock')
    ranges.sort()
    require(all(left[1] <= right[0] for left, right in zip(ranges, ranges[1:])), 'overlapping VMAs')
    for seed in anon_seeds:
        lineage = set()
        address = seed
        expected_root = get(seed, 'anon_vma')['root']
        while True:
            require(address not in lineage, 'anon_vma parent cycle')
            lineage.add(address)
            anon = get(address, 'anon_vma')
            require(anon['root'] == expected_root, 'inconsistent anon_vma lineage root')
            reached.add(address)
            root = get(anon['root'], 'anon_vma')
            require(root['parent'] == root['address'] == root['root'], 'invalid anon_vma root')
            reached.add(root['address'])
            if anon['parent'] == address:
                require(anon['root'] == address, 'non-root self-parent anon_vma')
                break
            address = anon['parent']
    require(reached == set(objects), 'unreachable inventory objects')
    counts = Counter(objects[address]['type'] for address in reached)
    requested = {kind: count * caches[kind]['sizeof'] for kind, count in counts.items()}
    charged = {kind: count * caches[kind]['slot_size'] for kind, count in counts.items()}
    aux = sum(charged.values())
    return {'schema_version': 1, 'status': 'decoder_validated', 'paper_eligible': False,
            'validation_scope': 'typed graph only; live collection and Maple active-slot decoding unvalidated',
            'phase': snapshot['phase'], 'object_counts': dict(sorted(counts.items())),
            'requested_type_bytes': requested, 'live_slot_bytes': charged,
            'reachable_aux_slot_bytes': aux, 'vm_pte_bytes': pte,
            'vm_pte_plus_reachable_aux_bytes': pte + aux,
            'rooted_pt_plus_aux_bytes': None if root_bytes is None else pte + root_bytes + aux,
            'shared_object_policy': 'unique reachable address once in this mm; not exclusive physical ownership',
            'excludes': ['mm_struct/task storage', 'global frame metadata', 'allocator reserves/fragmentation',
                         'detached retirement/preallocated Maple nodes', 'global/file reverse-map metadata']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(decode(json.loads(args.snapshot.read_text())), indent=2))
    except (ValueError, KeyError, TypeError) as error:
        parser.exit(1, f'Invalid snapshot: {error}\n')


if __name__ == '__main__':
    main()
