import copy
import unittest
from memory_components import components, corten_phase, linux_phase, radix_phase
from test_linux_mm_snapshot import fixture


class RequestedComponentTests(unittest.TestCase):
    def test_linux_root_and_actual_type_sizes_not_slot_total(self):
        snapshot = fixture()
        snapshot['pgd_allocation_bytes'] = 4096
        observed = {'status': 'read_only_collection_passed', 'repeat_identical': True, 'snapshot': snapshot}
        values = linux_phase(observed)
        requested = 2*17 + 18 + 19 + 2*20 + 2*21
        self.assertEqual(values['pt_bytes'], 12288)
        self.assertEqual(values['rooted_requested_bytes'], 12288 + requested)
        self.assertGreater(values['rooted_slot_bytes'], values['rooted_requested_bytes'])
        observed['snapshot']['pgd_allocation_bytes'] = None
        with self.assertRaises(ValueError):
            linux_phase(observed)

    def test_common_requested_measure_does_not_fabricate_radix_slots(self):
        values = components(8192, 900, 1024)
        corten = {'status': 'passed', 'component_bytes': {'READY': values}}
        self.assertEqual(corten_phase(corten, 'READY')['rooted_requested_bytes'], 9092)
        radix = {'status': 'source_records_validated', 'checks': {'complete': True},
                 'component_bytes': {'READY': {'pt_bytes': 8192, 'aux_requested_bytes': 900, 'aux_slot_bytes': None}},
                 'charged_auxiliary_bytes': None}
        result = radix_phase(radix, 'READY')
        self.assertEqual(result['rooted_requested_bytes'], 9092)
        self.assertIsNone(result['rooted_slot_bytes'])
        radix['charged_auxiliary_bytes'] = 1024
        with self.assertRaises(ValueError):
            radix_phase(radix, 'READY')
        broken = copy.deepcopy(corten)
        broken['component_bytes']['READY']['rooted_requested_bytes'] += 1
        with self.assertRaises(ValueError):
            corten_phase(broken, 'READY')


if __name__ == '__main__':
    unittest.main()
