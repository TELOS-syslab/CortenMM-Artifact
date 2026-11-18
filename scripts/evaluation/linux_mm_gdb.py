"""Read-only GDB Python collector for the separately built diagnostic Linux.

Invoke with runpy inside batch GDB, with LINUX_MM_REQUEST naming a frozen JSON
request. No inferior calls, writes, breakpoints, resume, or kernel modifications.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys

import gdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from linux_mm_snapshot import decode, maple_active_ranges, LINUX_SOURCE_SHA256, require


def number(value):
    return int(value)


def pointer(address, kind):
    return gdb.Value(address).cast(gdb.lookup_type('struct ' + kind).pointer())


def object_at(address, kind):
    return pointer(address, kind).dereference()


def array(value):
    lower, upper = value.type.range()
    return [number(value[index]) for index in range(lower, upper + 1)]


def offset(kind, member):
    value = gdb.lookup_type('struct ' + kind)
    fields = [field for field in value.fields() if field.name == member]
    require(len(fields) == 1 and fields[0].bitpos % 8 == 0, 'unresolved compiled member offset')
    return fields[0].bitpos // 8


def walk_list(head, kind, member, limit=65536):
    sentinel = number(head.address)
    address, previous, seen = number(head['next']), sentinel, set()
    displacement = offset(kind, member)
    while address != sentinel:
        require(address and address not in seen and len(seen) < limit, 'invalid/cyclic list')
        seen.add(address)
        value = object_at(address - displacement, kind)
        link = value[member]
        require(number(link['prev']) == previous, 'list backlink mismatch')
        yield value
        previous, address = address, number(link['next'])
    require(number(head['prev']) == previous, 'list tail mismatch')


def maybe(value, member):
    try:
        return number(value[member])
    except gdb.error as error:
        if 'no member named' in str(error):
            return None
        raise


def symbol_address(name):
    return number(gdb.parse_and_eval('&' + name))


def collect(request):
    receipt_path = Path(request['build_receipt'])
    receipt_bytes = receipt_path.read_bytes()
    require(hashlib.sha256(receipt_bytes).hexdigest() == request['build_receipt_sha256'], 'build receipt changed')
    build = json.loads(receipt_bytes)
    require(build['status'] == 'built' and build['source_archive_sha256'] == LINUX_SOURCE_SHA256,
            'unvalidated diagnostic source/build')
    require(not build['config_mismatches'], 'unresolved diagnostic configuration')
    require(Path(gdb.current_progspace().filename).resolve() == Path(build['products']['vmlinux']['path']).resolve(),
            'wrong GDB symbol image')
    require(request['all_vcpus_stopped'] is True, 'missing QMP stopped receipt')
    config = Path(build['products']['config']['path']).read_text()
    for setting in ['CONFIG_PGTABLE_LEVELS=4', 'CONFIG_PER_VMA_LOCK=y', 'CONFIG_DEBUG_INFO_DWARF5=y',
                    '# CONFIG_MITIGATION_PAGE_TABLE_ISOLATION is not set',
                    '# CONFIG_RANDOMIZE_BASE is not set', '# CONFIG_TRANSPARENT_HUGEPAGE is not set']:
        require(setting in config.splitlines(), 'wrong diagnostic config: ' + setting)
    require(number(gdb.lookup_type('unsigned long').sizeof) == 8, 'unsupported word size')
    init = gdb.parse_and_eval('init_task')
    candidates = [task for task in walk_list(init['tasks'], 'task_struct', 'tasks')
                  if number(task['pid']) == request['pid']]
    require(len(candidates) == 1, 'task identity is not unique')
    task = candidates[0]
    require(number(task['tgid']) == request['pid'], 'selected task is not group leader')
    require(number(task['start_boottime']) // 10000000 == request['start_ticks'], 'PID start time differs')
    mm_address = number(task['mm'])
    require(mm_address != 0, 'selected task has no user mm')
    mm = task['mm'].dereference()
    threads = list(walk_list(task['signal'].dereference()['thread_head'], 'task_struct', 'thread_node'))
    require(sorted(number(thread['pid']) for thread in threads) == sorted(request['tids']), 'thread membership differs')
    thread_states = []
    for thread in threads:
        require(number(thread['mm']) == mm_address and number(thread['tgid']) == request['pid'], 'thread/mm mismatch')
        # kernel/futex/waitwake.c uses TASK_INTERRUPTIBLE|TASK_FREEZABLE;
        # fs/pipe.c uses TASK_INTERRUPTIBLE. These exact pinned-source states
        # agree with the guest read/futex syscall gate, rather than just /proc S.
        expected_state = 1 if number(thread['pid']) == request['pid'] else 0x2001
        state = number(thread['__state'])
        require(state == expected_state, f'target tid {number(thread["pid"])} state {state:#x} differs from {expected_state:#x}')
        require(number(thread['on_cpu']) == 0, 'target thread is running')
        thread_states.append({'tid': number(thread['pid']), 'state': state, 'on_cpu': 0})
    proc_ranges = sorted(tuple(item) for item in request['maps'])
    task_size = number(mm['task_size'])
    static_gate = []
    outside = [item for item in proc_ranges if item[1] > task_size]
    if outside:
        # fs/proc/task_mmu.c appends get_gate_vma(), a static x86 vsyscall
        # descriptor outside mm_mt/map_count. Validate it, never charge a
        # fictitious per-process allocation or discard an arbitrary extra VMA.
        gate = gdb.parse_and_eval('gate_vma')
        region = (number(gate['vm_start']), number(gate['vm_end']))
        require(outside == [region] and number(gate['vm_mm']) == 0, 'unclassified proc-only VMA')
        require('[vsyscall]' in request['raw_proc_blocks']['maps'], 'missing source-bound static gate label')
        static_gate = [{'address': number(gate.address), 'range': region,
                        'source': 'arch/x86/entry/vsyscall/vsyscall_64.c:gate_vma',
                        'allocation': 'static global descriptor; excluded', 'charged_bytes': 0}]
        proc_ranges = [item for item in proc_ranges if item != region]
    require(number(mm['map_count']) == len(proc_ranges), 'proc maps and map_count differ')
    pte = number(mm['pgtables_bytes']['counter'])
    require(pte == request['proc_vm_pte_bytes'], 'VmPTE differs from stopped mm counter')
    require(number(mm['pgd']) % 4096 == 0, 'unaligned compiled PGD allocation')
    caches, objects, vmas, coverage, raw_nodes = {}, {}, set(), {}, []
    source_root = Path(build['source_root'])
    require('CONFIG_SPARSEMEM_VMEMMAP=y' in config.splitlines(), 'unsupported struct page model')
    if 'CONFIG_DYNAMIC_MEMORY_LAYOUT=y' in config.splitlines():
        page_offset = number(gdb.parse_and_eval('page_offset_base'))
        vmemmap = number(gdb.parse_and_eval('vmemmap_base'))
    else:
        # Exact pinned source constants, selected by this compiled configuration.
        header = (source_root / 'arch/x86/include/asm/page_64_types.h').read_text()
        page_offset = int(re.search(r'#define __PAGE_OFFSET_BASE_L4\s+_AC\((0x[0-9a-f]+), UL\)', header).group(1), 16)
        header = (source_root / 'arch/x86/include/asm/pgtable_64_types.h').read_text()
        vmemmap = int(re.search(r'#define __VMEMMAP_BASE_L4\s+(0x[0-9a-f]+)UL', header).group(1), 16)
    page_struct_size = number(gdb.lookup_type('struct page').sizeof)
    max_pfn = number(gdb.parse_and_eval('max_pfn'))
    pgt_slab = number(gdb.parse_and_eval('PGTY_slab'))
    allocations = {
        'vm_area_struct': ('vm_area_cachep', 'kernel/fork.c:vm_area_alloc'),
        'maple_node': ('maple_node_cache', 'lib/maple_tree.c:mt_alloc_one'),
        'anon_vma': ('anon_vma_cachep', 'mm/rmap.c:anon_vma_alloc'),
        'anon_vma_chain': ('anon_vma_chain_cachep', 'mm/rmap.c:anon_vma_chain_alloc'),
        'vma_lock': ('vma_lock_cachep', 'kernel/fork.c:vma_lock_alloc'),
    }
    for kind, (symbol, source) in allocations.items():
        cache_pointer = gdb.parse_and_eval(symbol)
        cache = cache_pointer.dereference()
        caches[kind] = {'sizeof': number(gdb.lookup_type('struct ' + kind).sizeof),
                        'cache_address': number(cache_pointer), 'cache_symbol': symbol,
                        'cache_name': cache['name'].string(), 'allocation_source': source,
                        'object_size': number(cache['object_size']), 'slot_size': number(cache['size']),
                        'align': number(cache['align']), 'red_left_pad': number(cache['red_left_pad'])}

    def add(record):
        address = record['address']
        cache = caches[record['type']]
        physical = address - page_offset
        require(0 <= physical < max_pfn * 4096, 'object outside source-bound direct map')
        page_address = vmemmap + (physical // 4096) * page_struct_size
        page = object_at(page_address, 'page')
        compound_head = number(page['compound_head'])
        if compound_head & 1:
            page_address = compound_head - 1
            page = object_at(page_address, 'page')
        require(number(page['page_type']) >> 24 == pgt_slab, 'reachable object is not on a slab page')
        slab = object_at(page_address, 'slab')
        require(number(slab['slab_cache']) == cache['cache_address'], 'object actual slab/cache differs from allocation source')
        require((page_address - vmemmap) % page_struct_size == 0, 'unaligned vmemmap page pointer')
        slab_base = page_offset + ((page_address - vmemmap) // page_struct_size) * 4096
        relative = address - slab_base - cache['red_left_pad']
        require(relative >= 0 and relative % cache['slot_size'] == 0, 'object is not at an actual slab slot start')
        slot = relative // cache['slot_size']
        require(slot < number(slab['objects']), 'object beyond actual slab slots')
        record['slab_binding'] = {'head_page': page_address, 'cache_address': number(slab['slab_cache']),
                                  'page_type': number(page['page_type']), 'slot_index': slot,
                                  'slab_objects': number(slab['objects']), 'slot_size': cache['slot_size']}
        if address in objects:
            require(objects[address] == record, 'object address/type/content changed')
        else:
            require(len(objects) < 1000000, 'unbounded object graph')
            objects[address] = record
        require(address % caches[record['type']]['align'] == 0, 'object/cache alignment mismatch')

    mt = mm['mm_mt']
    root = number(mt['ma_root'])
    mt_address = number(mt.address)
    source_file = Path(build['source_root']) / 'lib/maple_tree.c'
    source_proof = 'linux6.13.8:ma_data_end:' + hashlib.sha256(source_file.read_bytes()).hexdigest()

    def leaf(address, lower, upper):
        value = object_at(address, 'vm_area_struct')
        require(number(value['vm_mm']) == mm_address, 'foreign VMA in Maple tree')
        require(number(value['vm_start']) <= lower <= upper < number(value['vm_end']), 'Maple leaf/VMA range mismatch')
        vmas.add(address)
        coverage.setdefault(address, []).append((lower, upper))

    def maple(entry, lower, upper, parent=None, ancestors=()):
        address, kind_number = entry & ~255, (entry >> 3) & 15
        require(address not in ancestors and address not in objects, 'Maple cycle/repeated parent')
        require(kind_number in (1, 2, 3), 'unsupported dense/reserved Maple node')
        require((entry & 0x83) == (2 if parent is None else 0), 'invalid encoded Maple pointer flags')
        value = object_at(address, 'maple_node')
        encoded_parent = number(value['parent'])
        if parent is None:
            require(encoded_parent & 1 and (encoded_parent & ~1) == mt_address, 'wrong root parent')
        else:
            require(not (encoded_parent & 1) and (encoded_parent & ~255) == parent, 'wrong Maple parent')
        kind = {1: 'leaf_64', 2: 'range_64', 3: 'arange_64'}[kind_number]
        data = value['ma64' if kind_number == 3 else 'mr64']
        pivots = array(data['pivot'])
        slots = array(data['slot'])
        end = number(data['meta']['end'])
        ranges = maple_active_ranges(kind, pivots, slots, end, lower, upper)
        active = [reference for _, _, reference in ranges if reference]
        add({'address': address, 'type': 'maple_node', 'node_type': kind,
             'active_extent_source': source_proof,
             'active_references': active if kind_number == 1 else [reference & ~255 for reference in active]})
        raw_nodes.append({'address': address, 'encoded_entry': entry, 'encoded_parent': encoded_parent,
                          'type': kind, 'lower': lower, 'upper': upper, 'pivots': pivots,
                          'slots': slots, 'metadata_end': end, 'active_ranges': ranges})
        for first, last, reference in ranges:
            if reference:
                if kind_number == 1:
                    leaf(reference, first, last)
                else:
                    maple(reference, first, last, address, ancestors + (address,))

    if root:
        if root & 3 == 2:
            maple(root, 0, (1 << 64) - 1)
            decoded_root = root & ~255
        else:
            require(root & 3 == 0, 'unsupported direct-root tag')
            # Direct root represents index zero only; a normal page-sized VMA
            # cannot occupy it. Keep an explicit gate rather than guess ranges.
            raise ValueError('unsupported direct-root VMA encoding in live collector')
    else:
        decoded_root = 0
    require(len(vmas) == number(mm['map_count']), 'walked VMA count differs')
    observed_ranges, anon_pending = [], set()
    allowed_special = {symbol_address(name): name for name in ('vdso_mapping', 'vvar_mapping', 'vvar_vclock_mapping')}
    allowed_ops = {symbol_address(name): name for name in
                   ('generic_file_vm_ops', 'special_mapping_vmops', 'shmem_vm_ops')}
    for address in sorted(vmas):
        value = object_at(address, 'vm_area_struct')
        start, end = number(value['vm_start']), number(value['vm_end'])
        portions = sorted(coverage[address])
        require(portions[0][0] == start and portions[-1][1] + 1 == end and
                all(left[1] + 1 == right[0] for left, right in zip(portions, portions[1:])),
                'VMA not covered exactly once by Maple intervals')
        observed_ranges.append((start, end))
        for field in ('anon_name', 'vm_policy', 'numab_state'):
            require(maybe(value, field) in (None, 0), 'unsupported VMA extra payload: ' + field)
        try:
            require(number(value['vm_userfaultfd_ctx']['ctx']) == 0, 'unsupported userfaultfd payload')
        except gdb.error as error:
            if 'no member named' not in str(error):
                raise
        private = number(value['vm_private_data'])
        require(not private or private in allowed_special, 'unsupported VMA private payload')
        ops = number(value['vm_ops'])
        require(not ops or ops in allowed_ops, 'unsupported dynamic/unknown VMA operations')
        require(not private or ops == symbol_address('special_mapping_vmops'), 'special payload with wrong operations')
        chains = []
        for chain in walk_list(value['anon_vma_chain'], 'anon_vma_chain', 'same_vma'):
            chain_address, anon_address = number(chain.address), number(chain['anon_vma'])
            require(number(chain['vma']) == address, 'anon chain VMA mismatch')
            chains.append(chain_address)
            anon_pending.add(anon_address)
            add({'address': chain_address, 'type': 'anon_vma_chain', 'vma': address, 'anon_vma': anon_address})
        anon = number(value['anon_vma'])
        if anon:
            anon_pending.add(anon)
        lock = number(value['vm_lock'])
        add({'address': lock, 'type': 'vma_lock'})
        add({'address': address, 'type': 'vm_area_struct', 'vm_mm': mm_address,
             'vm_start': start, 'vm_end': end, 'anon_vma': anon, 'anon_chains': chains, 'vma_lock': lock,
             'vm_file': number(value['vm_file']), 'vm_ops': ops, 'static_vm_ops': allowed_ops.get(ops),
             'static_special_mapping': allowed_special.get(private)})
    require(sorted(observed_ranges) == proc_ranges, 'proc/Maple VMA ranges differ')
    while anon_pending:
        address = anon_pending.pop()
        if address in objects:
            require(objects[address]['type'] == 'anon_vma', 'anon reference type collision')
            continue
        value = object_at(address, 'anon_vma')
        require(number(value['refcount']['counter']) > 0, 'dead anon_vma')
        parent, anon_root = number(value['parent']), number(value['root'])
        add({'address': address, 'type': 'anon_vma', 'root': anon_root, 'parent': parent})
        anon_pending.update(item for item in (parent, anon_root) if item not in objects)
    snapshot = {'schema_version': 1, 'linux_version': '6.13.8', 'source_archive_sha256': LINUX_SOURCE_SHA256,
                'phase': request['phase'], 'all_vcpus_stopped': True, 'pid': request['pid'],
                'start_ticks': request['start_ticks'], 'mm': mm_address, 'task_size': number(mm['task_size']),
                'map_count': number(mm['map_count']), 'pgtables_bytes': pte,
                'proc_vm_pte_bytes': request['proc_vm_pte_bytes'], 'pgd_allocation_bytes': 4096,
                'maple_root': decoded_root, 'per_vma_lock_enabled': True, 'types': caches,
                'objects': sorted(objects.values(), key=lambda item: item['address']),
                'raw_maple_nodes': raw_nodes, 'build_receipt_sha256': request['build_receipt_sha256'],
                'elf_build_id': build['elf_build_id'], 'trial_nonce': request['trial_nonce'],
                'thread_states': sorted(thread_states, key=lambda item: item['tid']),
                'static_proc_gate': static_gate,
                'slab_address_model': {'page_offset': page_offset, 'vmemmap': vmemmap,
                                       'page_struct_size': page_struct_size, 'max_pfn': max_pfn,
                                       'PGTY_slab': pgt_slab}}
    decode(snapshot)
    return snapshot


def main():
    request_path = Path(os.environ['LINUX_MM_REQUEST'])
    request = json.loads(request_path.read_text())
    output = Path(request['output'])
    require(not output.exists(), 'snapshot output already exists')
    try:
        first = collect(request)
        second = collect(request)
        require(first == second, 'stopped guest inventory changed')
        record = {'status': 'read_only_collection_passed', 'snapshot': first,
                  'decoded': decode(first), 'repeat_identical': True}
    except Exception as error:
        record = {'status': 'read_only_collection_failed', 'error': str(error)}
    output.write_text(json.dumps(record, indent=2) + '\n')


if __name__ == '__main__':
    main()
