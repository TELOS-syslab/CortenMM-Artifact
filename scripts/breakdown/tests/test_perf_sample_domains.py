#!/usr/bin/env python3
"""Linux frame-domain regressions, including a retained library callchain."""
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import perf_samples as candidate
K = '[kernel.kallsyms]'
UNKNOWN = ('[unknown]', '[unknown]', 0)
FAULT = [('do_user_addr_fault', K, 0xffffffffb006aeb7),
         ('exc_page_fault', K, 0xffffffffb0e40497),
         ('asm_exc_page_fault', K, 0xffffffffb10011b6)]
USER = ('main', '/arbitrary/program', 0x401ac1)
META = {'window': {'begin_ns': 0, 'end_ns': 10**10},
        'uname': {'system': 'Linux', 'machine': 'x86_64'}}


def sample(frames, misc='K'):
    return {'misc': misc, 'frames': [f[:2] for f in frames],
            'frame_ips': [f[2] for f in frames]}


class DomainTests(unittest.TestCase):
    def classify(self, frames, misc='K', max_stack=127, architecture='x86_64'):
        return candidate.classify(sample(frames, misc), max_stack, architecture)[0]

    def test_saved_library_only_transition(self):
        text = (HERE / 'fixtures/linux-execve-callchain.txt').read_text()
        parsed, problems, lost = candidate.parse(text)
        self.assertEqual((problems, lost, len(parsed)), ([], 0, 1))
        out, selected = candidate.summarize(META, text)
        self.assertEqual(selected[0]['phase'], 'other_kernel')
        self.assertEqual(selected[0]['frame_domains'], ['kernel'] * 15 + ['user'])
        self.assertEqual(selected[0]['frames'], parsed[0]['frames'])
        self.assertEqual(selected[0]['frame_ips'], parsed[0]['frame_ips'])
        self.assertEqual(out['accounting']['sample_weight'], 1003009)
        for s in (parsed[0], dict(parsed[0], frames=parsed[0]['frames'][:-1],
                                 frame_ips=parsed[0]['frame_ips'][:-1])):
            self.assertEqual(candidate.classify(s, 127, 'x86_64')[0], 'other_kernel')

    def test_fault_tail_invariance_and_no_path_whitelist(self):
        for dso in ('/arbitrary/program', '/different/lib.so', '[vdso]', 'renamed'):
            with self.subTest(dso=dso):
                tail = [('main', dso, 0x401ac1), UNKNOWN]
                self.assertEqual(self.classify(FAULT + tail), self.classify(FAULT))
                self.assertEqual(self.classify(FAULT + tail), 'page_fault')

    def test_no_user_symbols_in_semantic_classification(self):
        for name in ('handle_mm_fault', 'schedule', '__x64_sys_mprotect'):
            self.assertEqual(self.classify([('leaf', K, 0xffffffff81234567),
                                           (name, '/any/library', 0x7f000001)]), 'other_kernel')

    def test_unknown_user_and_jit_frames_do_not_reduce_kernel_coverage(self):
        for tail in ([('[unknown]', '[unknown]', 0x1234)],
                     [('[unknown]', '/jit/generated', 0x700000001234)],
                     [('jit_function', '[unknown]', 0x700000001234)],
                     [USER, ('[unknown]', '[unknown]', 0x700000001234), UNKNOWN],
                     [('[unknown]', '[unknown]', 0x1234), UNKNOWN]):
            self.assertEqual(self.classify(FAULT + tail), 'page_fault')
        for ip in (0xffffffff81234567, 0x800000001234, 0xffffffffff600000):
            self.assertEqual(self.classify(FAULT + [USER, ('[unknown]', '[unknown]', ip)]), 'unknown')

    def test_missing_wrong_architecture(self):
        for architecture in (None, 'aarch64', 'i386', '/arbitrary/program'):
            self.assertEqual(self.classify(FAULT + [USER, UNKNOWN], architecture=architecture), 'unknown')

    def test_metadata_gate(self):
        text = (HERE / 'fixtures/linux-execve-callchain.txt').read_text()
        for uname in ({}, {'machine': 'x86_64'}, {'system': 'Other', 'machine': 'x86_64'},
                      {'system': 'Linux', 'machine': 'aarch64'}):
            meta = dict(META, uname=uname)
            _, selected = candidate.summarize(meta, text)
            self.assertEqual(selected[0]['phase'], 'unknown')

    def test_domain_boundaries(self):
        for ip in (1, (1 << 47) - 4097):
            self.assertEqual(candidate.frame_domain(ip, 'x86_64'), 'user')
        for ip in (0xffff800000000000, 0xffffffffff5fffff, 0xffffffffff601000,
                   (1 << 64) - 4096):
            self.assertEqual(candidate.frame_domain(ip, 'x86_64'), 'kernel')
        for ip in (0, -1, True, '123', (1 << 47) - 4096, (1 << 47),
                   (1 << 56) - 4097, 0xff00000000000000, 0xffff7fffffffffff,
                   0xffffffffff600000, 0xffffffffff600fff, (1 << 64) - 4095,
                   (1 << 64) - 128, (1 << 64), (1 << 65)):
            self.assertEqual(candidate.frame_domain(ip, 'x86_64'), 'unknown', hex(ip) if type(ip) is int else repr(ip))

    def test_kernel_unknowns_and_modules_never_hidden(self):
        for bad in (('[unknown]', K, 0xffffffff81234567),
                    ('[unknown]', '[unknown]', 0xffffffff81234567),
                    ('leaf', '[module]', 0xffffffffa1234567),
                    ('leaf', '/lib/modules/file.ko', 0xffffffffa1234567),
                    ('leaf', '/arbitrary/program', 0xffffffff81234567)):
            for frames in ([bad] + FAULT + [USER, UNKNOWN], FAULT + [bad, USER],
                           FAULT + [USER, bad]):
                self.assertEqual(self.classify(frames), 'unknown')

    def test_kernel_interleave_and_low_kernel_dso_conflict(self):
        self.assertEqual(self.classify(FAULT + [USER, FAULT[0]]), 'unknown')
        self.assertEqual(self.classify(FAULT + [('schedule', K, 0x1234)]), 'unknown')

    def test_no_kernel_prefix(self):
        self.assertEqual(self.classify([USER, UNKNOWN]), 'unknown')
        self.assertEqual(self.classify([]), 'unknown')

    def test_only_terminal_null_after_user(self):
        for frames in (FAULT + [UNKNOWN], FAULT + [UNKNOWN, USER],
                       FAULT + [USER, UNKNOWN, USER], FAULT + [USER, UNKNOWN, UNKNOWN],
                       FAULT + [USER, ('named', '[unknown]', 0)],
                       FAULT + [USER, ('[unknown]', '[unknown]', False)]):
            self.assertEqual(self.classify(frames), 'unknown')
        self.assertEqual(self.classify(FAULT + [USER, UNKNOWN]), 'page_fault')

    def test_missing_and_misaligned_ips(self):
        s = sample(FAULT + [USER, UNKNOWN])
        for ips in ([], [0], s['frame_ips'] + [0]):
            self.assertEqual(candidate.classify(dict(s, frame_ips=ips), 127, 'x86_64')[0], 'unknown')
        del s['frame_ips']
        self.assertEqual(candidate.classify(s, 127, 'x86_64')[0], 'unknown')

    def test_full_stack_limit_still_counts_user_tail(self):
        self.assertEqual(self.classify(FAULT, max_stack=3), 'unknown')
        self.assertEqual(self.classify(FAULT + [USER, UNKNOWN], max_stack=5), 'unknown')

    def test_privilege_checks_unchanged(self):
        self.assertEqual(self.classify([UNKNOWN], misc='U', architecture=None), 'user')
        for misc in ('G', 'H', '?', 'KU'):
            self.assertEqual(self.classify(FAULT, misc=misc), 'unknown')

    def test_fault_example_raw_preservation(self):
        text = '''486/486 [013] K 6.053930234: 1003009 cpu-clock:
 ffffffffb006aeb7 do_user_addr_fault ([kernel.kallsyms])
 ffffffffb0e40497 exc_page_fault ([kernel.kallsyms])
 ffffffffb10011b6 asm_exc_page_fault ([kernel.kallsyms])
 401ac1 main (/arbitrary/program)
 0 [unknown] ([unknown])
'''
        out, selected = candidate.summarize(META, text)
        self.assertEqual(selected[0]['phase'], 'page_fault')
        self.assertEqual(selected[0]['frames'], sample(FAULT + [USER, UNKNOWN])['frames'])
        self.assertEqual(selected[0]['frame_ips'], sample(FAULT + [USER, UNKNOWN])['frame_ips'])
        self.assertEqual(selected[0]['frame_domains'], ['kernel'] * 3 + ['user', 'unknown'])
        self.assertEqual(out['accounting']['sample_weight'], 1003009)
        self.assertEqual(out['accounting']['samples'], 1)
        self.assertEqual(out['validity'], 'valid')


if __name__ == '__main__':
    unittest.main()
