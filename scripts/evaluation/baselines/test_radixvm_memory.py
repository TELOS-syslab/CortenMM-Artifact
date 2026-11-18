import unittest
from radixvm_memory import review


def serial(workers=3, layout='contiguous-balanced'):
    touched = 16384 if layout == 'contiguous-balanced' else 16384 // workers * workers
    lines = [f'RADIX_MEMORY_CONFIG workers={workers} bytes=67108864 pages=16384 layout={layout} address_policy=kernel-unused-area']
    lines += [f'RADIX_MEMORY_WORKER worker={i} tid={10+i} requested_core={i} affinity_result=0' for i in range(workers)]
    lines += [f'RADIX_MEMORY_PHASE phase=BASELINE workers={workers} pt_pages=10 pt_bytes=40960 aux_requested_bytes=777',
              f'RADIX_MEMORY_PHASE phase=READY workers={workers} pt_pages=43 pt_bytes=176128 aux_requested_bytes=888',
              f'RADIX_MEMORY_PASS workers={workers} mapped_bytes=67108864 touched_bytes={touched*4096} base=0x100000000 end=0x103ffffff offset_2m=0 offset_1g=0 spans_2m=32 spans_1g=1']
    return '\n'.join(lines)


class RadixMemoryTests(unittest.TestCase):
    def test_requested_totals_preserve_unknown_charged_bytes(self):
        result = review(serial(), 3, 'contiguous-balanced')
        self.assertEqual(result['status'], 'source_records_validated')
        self.assertEqual(result['delta_component_bytes']['rooted_requested_bytes'], 135168+111)
        self.assertIsNone(result['charged_auxiliary_bytes'])
        self.assertFalse(result['paper_eligible'])
        self.assertEqual(review(serial(layout='contiguous-floor'), 3, 'contiguous-floor')['touched_bytes'], 67104768)

    def test_malformed_duplicate_wrong_size_range_and_affinity_fail(self):
        raw = serial()
        broken = [raw + '\nRADIX_MEMORY_WORKER malformed', raw.replace('tid=12', 'tid=11'),
                  raw.replace('worker=2', 'worker=1'), raw.replace('requested_core=2', 'requested_core=3'),
                  raw.replace('affinity_result=0', 'affinity_result=-1'), raw.replace('pt_bytes=176128', 'pt_bytes=43'),
                  raw.replace('touched_bytes=67108864', 'touched_bytes=67104768'),
                  raw.replace('end=0x103ffffff', 'end=0xffffffffffffffff'), raw + '\nRADIX_MEMORY_FAIL changed',
                  raw.replace('spans_2m=32', 'spans_2m=33'),
                  raw.replace('phase=BASELINE', 'phase=READY')]
        for changed in broken:
            with self.subTest(changed=changed):
                self.assertEqual(review(changed, 3, 'contiguous-balanced')['status'], 'failed')


if __name__ == '__main__':
    unittest.main()
