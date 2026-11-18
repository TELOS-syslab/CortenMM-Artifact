"""Synthetic graph controls, never Linux measurements or compiled object sizes."""
import copy
import unittest
from linux_mm_snapshot import decode, maple_active_ranges, LINUX_SOURCE_SHA256


def fixture():
    kinds = ('vm_area_struct', 'maple_node', 'anon_vma', 'anon_vma_chain', 'vma_lock')
    # Deliberately artificial sizes check dynamic slot charges, not sizeof guesses.
    types = {kind: {'sizeof': 17 + i, 'object_size': 24 + i, 'slot_size': 37 + i,
                    'cache_address': 50000 + i, 'cache_symbol': kind + '_fixture_cache',
                    'allocation_source': 'synthetic fixture'} for i, kind in enumerate(kinds)}
    return {'schema_version': 1, 'linux_version': '6.13.8', 'source_archive_sha256': LINUX_SOURCE_SHA256,
            'phase': 'READY', 'all_vcpus_stopped': True, 'pid': 100, 'start_ticks': 10,
            'mm': 9000, 'map_count': 2, 'pgtables_bytes': 8192, 'proc_vm_pte_bytes': 8192,
            'pgd_allocation_bytes': None, 'task_size': 1 << 47, 'maple_root': 256,
            'per_vma_lock_enabled': True, 'types': types,
            'objects': [
                {'address': 256, 'type': 'maple_node', 'node_type': 'leaf_64',
                 'active_extent_source': 'synthetic fixture', 'active_references': [4096, 8192]},
                *[{'address': address, 'type': 'vm_area_struct', 'vm_mm': 9000,
                   'vm_start': start, 'vm_end': start + 4096, 'anon_vma': 16384,
                   'anon_chains': [chain], 'vma_lock': lock}
                  for address, start, chain, lock in [(4096, 0, 20000, 30000), (8192, 8192, 21000, 31000)]],
                {'address': 16384, 'type': 'anon_vma', 'root': 16384, 'parent': 16384},
                {'address': 20000, 'type': 'anon_vma_chain', 'vma': 4096, 'anon_vma': 16384},
                {'address': 21000, 'type': 'anon_vma_chain', 'vma': 8192, 'anon_vma': 16384},
                {'address': 30000, 'type': 'vma_lock'}, {'address': 31000, 'type': 'vma_lock'}]}


class DecoderTests(unittest.TestCase):
    def test_partial_node_excludes_overlapping_metadata_and_stale_slots(self):
        # A nonzero stale last slot is not a VMA when mr64.meta is in use.
        ranges = maple_active_ranges('leaf_64', [9, 0, 0], [100, 200, 999, 888], 1, 0, 99)
        self.assertEqual(ranges, [(0, 9, 100), (10, 99, 200)])

    def test_full_node_extent_comes_from_last_pivot_not_metadata(self):
        self.assertEqual(maple_active_ranges('range_64', [9, 19, 29], [1, 2, 3, 4], 0, 0, 39),
                         [(0, 9, 1), (10, 19, 2), (20, 29, 3), (30, 39, 4)])
        self.assertEqual(maple_active_ranges('leaf_64', [9, 19, 29], [1, 2, 3, 999], 0, 0, 29),
                         [(0, 9, 1), (10, 19, 2), (20, 29, 3)])
        self.assertEqual(maple_active_ranges('arange_64', [9, 0], [1, 2, 999], 1, 0, 39),
                         [(0, 9, 1), (10, 39, 2)])

    def test_invalid_live_maple_shapes_fail_closed(self):
        for args in [('dense', [0], [1, 2], 0, 0, 99),
                     ('leaf_64', [0], [1, 2], 2, 0, 99),
                     ('range_64', [30, 20, 40], [1, 2, 3, 4], 0, 0, 99)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                maple_active_ranges(*args)

    def test_shared_anon_dedup_and_dynamic_slot_sizes(self):
        result = decode(fixture())
        self.assertEqual(result['object_counts'], {'vm_area_struct': 2, 'maple_node': 1,
                         'anon_vma': 1, 'anon_vma_chain': 2, 'vma_lock': 2})
        self.assertEqual(result['reachable_aux_slot_bytes'], 2*37 + 38 + 39 + 2*40 + 2*41)
        self.assertIsNone(result['rooted_pt_plus_aux_bytes'])
        self.assertFalse(result['paper_eligible'])

    def test_observed_root_allocation_is_separate(self):
        data = fixture()
        data['pgd_allocation_bytes'] = 8192
        result = decode(data)
        self.assertEqual(result['rooted_pt_plus_aux_bytes'], result['vm_pte_plus_reachable_aux_bytes'] + 8192)

    def test_invalid_inventories_fail_closed(self):
        changes = [
            lambda d: d.update(map_count=3),
            lambda d: d.update(proc_vm_pte_bytes=4096),
            lambda d: d.update(source_archive_sha256='0'*64),
            lambda d: d.update(all_vcpus_stopped=False),
            lambda d: d['objects'][1].update(vm_mm=9001),
            lambda d: d['objects'][4].update(vma=8192),
            lambda d: d['objects'].append(copy.deepcopy(d['objects'][0])),
            lambda d: d['types']['anon_vma'].update(slot_size=1),
            lambda d: d['objects'].append({'address': 99999, 'type': 'vma_lock'}),
            lambda d: d['objects'][0].update(node_type='range_64', active_references=[256]),
            lambda d: d['objects'][0].update(active_extent_source=None),
        ]
        for change in changes:
            with self.subTest(change=change):
                data = fixture()
                change(data)
                with self.assertRaises(ValueError):
                    decode(data)

    def test_direct_root_and_no_per_vma_lock(self):
        data = fixture()
        data['maple_root'] = 4096
        data['map_count'] = 1
        data['per_vma_lock_enabled'] = False
        data['objects'] = [obj for obj in data['objects'] if obj['address'] in (4096, 16384, 20000)]
        data['objects'][0]['vma_lock'] = None
        self.assertEqual(decode(data)['object_counts']['vm_area_struct'], 1)


if __name__ == '__main__':
    unittest.main()
