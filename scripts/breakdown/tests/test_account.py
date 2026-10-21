import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from account import account
from perf_samples import summarize, classify
from corten_events import normalize


def meta(end=100, cpus=(0,)):
    return {'window': {'begin_ns': 0, 'end_ns': end},
            'scope': {'root_tid': 1, 'cpu_ids': list(cpus)},
            'collector': {'complete_hooks': True},
            'initial_tasks': [{'tid': 1, 'base': 'user'}],
            'initial_cpus': [{'cpu': c, 'tid': 1 if c == 0 else None} for c in cpus]}


def event(ts, kind, **kw):
    return dict(ts_ns=ts, event=kind, **kw)


def phases(result, key='exclusive_cpu_ns'):
    return {p['id']: p[key] for p in result['phases']}


class Accounting(unittest.TestCase):
    def test_nested_fault_error_and_irq(self):
        r = account(meta(), [event(10, 'enter', tid=1, cpu=0, phase='mmap'),
                             event(20, 'enter', tid=1, cpu=0, phase='page_fault'),
                             event(25, 'irq_enter', cpu=0), event(28, 'irq_enter', cpu=0),
                             event(32, 'irq_exit', cpu=0), event(35, 'irq_exit', cpu=0),
                             event(40, 'exit', tid=1, cpu=0, phase='page_fault', error=True),
                             event(60, 'exit', tid=1, cpu=0, phase='mmap')])
        self.assertEqual(r['validity'], 'valid', r['invalid_reasons'])
        self.assertEqual({k: phases(r)[k] for k in ['user', 'mmap', 'page_fault', 'interrupt']},
                         dict(user=50, mmap=30, page_fault=10, interrupt=10))
        self.assertEqual(phases(r, 'inclusive_cpu_ns')['mmap'], 50)
        self.assertEqual(phases(r, 'inclusive_cpu_ns')['page_fault'], 20)
        self.assertEqual(phases(r, 'errors')['page_fault'], 1)
        self.assertEqual(sum(phases(r).values()), 100)

    def test_sleep_migration_parallel_and_unrelated(self):
        r = account(meta(cpus=(0, 1)), [event(10, 'enter', tid=1, cpu=0, phase='mmap'),
            event(20, 'fork', tid=1, child_tid=2),
            event(20, 'switch', cpu=0, prev_tid=1, next_tid=9),
            event(30, 'switch', cpu=1, prev_tid=None, next_tid=2),
            event(30, 'mode', cpu=1, tid=2, phase='user'),
            event(40, 'switch', cpu=0, prev_tid=9, next_tid=2),
            event(40, 'switch', cpu=1, prev_tid=2, next_tid=1),
            event(60, 'exit', cpu=1, tid=1, phase='mmap')])
        self.assertEqual(r['validity'], 'valid', r['invalid_reasons'])
        self.assertEqual(phases(r)['mmap'], 30)
        self.assertEqual(next(p for p in r['operation_latency'] if p['id'] == 'mmap')['total_wall_ns'], 50)
        self.assertEqual(r['accounting']['active_cpu_ns'], 150)
        self.assertEqual(r['accounting']['offcpu_ns'], 30)
        self.assertEqual(r['accounting']['idle_cpu_ns'], 30)
        self.assertEqual(r['accounting']['unrelated_cpu_ns'], 20)
        self.assertEqual(r['scope']['included_tids'], [1, 2])

    def test_irq_on_idle_cpu_is_unscoped_interrupt_not_idle(self):
        r = account(meta(cpus=(0, 1)), [event(10, 'irq_enter', cpu=1), event(30, 'irq_exit', cpu=1)])
        self.assertEqual(r['validity'], 'valid')
        self.assertEqual(r['accounting']['idle_cpu_ns'], 80)
        self.assertEqual(r['accounting']['unrelated_cpu_ns'], 20)
        self.assertEqual(r['accounting']['unscoped_interrupt_cpu_ns'], 20)

    def test_mid_operation_common_window(self):
        m = meta()
        m['window'].update(begin_ns=30, capture_begin_ns=0)
        r = account(m, [event(10, 'enter', cpu=0, tid=1, phase='mmap')])
        self.assertEqual(phases(r)['mmap'], 70)
        self.assertEqual(phases(r, 'entries')['mmap'], 0)
        self.assertEqual(r['boundary']['open_stacks'], {'1': ['mmap']})
        self.assertEqual(r['validity'], 'valid')

    def test_lost_unmatched_clock_reverse_and_duplicate_cpu_rejected(self):
        cases = [
            [event(10, 'lost', count=5)],
            [event(10, 'exit', tid=1, phase='mmap')],
            [event(20, 'marker'), event(10, 'marker')],
            [event(10, 'switch', cpu=1, prev_tid=None, next_tid=1)],
            [{'ts_ns': 'bad', 'event': 'enter'}],
            [event(10, 'enter', tid=1, phase='garbage')],
        ]
        for records in cases:
            with self.subTest(records=records):
                self.assertEqual(account(meta(cpus=(0, 1)), records)['validity'], 'invalid')

    def test_missing_initial_state_and_incomplete_hooks_not_silently_idle(self):
        m = meta()
        m['initial_cpus'] = []
        m['collector']['complete_hooks'] = False
        r = account(m, [])
        self.assertEqual(r['validity'], 'invalid')
        self.assertEqual(r['accounting']['unknown_capacity_ns'], 100)
        self.assertEqual(r['accounting']['idle_cpu_ns'], 0)

    def test_sequence_gaps_and_overflow(self):
        m = meta(); m['max_depth'] = 1
        r = account(m, [event(1, 'enter', tid=1, cpu=0, seq=0, phase='mmap'),
                        event(2, 'enter', tid=1, cpu=0, seq=2, phase='page_fault')])
        self.assertEqual(r['validity'], 'invalid')
        self.assertEqual(r['accounting']['stack_overflows'], 1)


class Sampling(unittest.TestCase):
    def test_privilege_nested_and_unresolved(self):
        sample = {'misc': 'K', 'frames': [('lock', '[kernel.kallsyms]'),
                  ('handle_mm_fault', '[kernel.kallsyms]'), ('do_mmap', '[kernel.kallsyms]')],
                  'frame_ips': [0xffffffff81000001, 0xffffffff81000002, 0xffffffff81000003]}
        self.assertEqual(classify(sample, 127, 'x86_64')[0], 'page_fault')
        sample['frames'].append(('[unknown]', '[unknown]'))
        sample['frame_ips'].append(0)
        self.assertEqual(classify(sample, 127, 'x86_64')[0], 'unknown')
        sample['misc'] = 'U'
        self.assertEqual(classify(sample, 127, 'x86_64')[0], 'user')
        sample['misc'] = 'G'
        self.assertEqual(classify(sample, 127, 'x86_64')[0], 'unknown')

    def test_perf_real_format_period_weights_never_exact_ns(self):
        text = '''      4/4       [104] U      7176.094965650:   10101010 cpu-clock:
                  533172 _PyEval_EvalFrameDefault (/usr/bin/python3.11)

      4/4       [104] K      7176.105064740:   20202020 cpu-clock:
                  ffffffff81000001 handle_mm_fault ([kernel.kallsyms])
                  ffffffff81000002 do_mmap ([kernel.kallsyms])
'''
        r, samples = summarize({'window': {'begin_ns': 0, 'end_ns': 10**15},
                                'uname': {'system': 'Linux', 'machine': 'x86_64'}}, text)
        self.assertEqual(r['validity'], 'valid')
        self.assertEqual(len(samples), 2)
        self.assertIsNone(r['accounting']['active_cpu_ns'])
        self.assertIsNone(phases(r)['page_fault'])
        self.assertEqual(phases(r, 'sample_weight')['page_fault'], 20202020)
        self.assertEqual(phases(r, 'estimated_fraction_active_cpu')['page_fault'], 2/3)

    def test_loss_and_malformed_not_ignored(self):
        r, _ = summarize({'window': {'begin_ns': 0, 'end_ns': 10}}, 'PERF_RECORD_LOST 12\ngarbage')
        self.assertEqual(r['validity'], 'invalid')


class Corten(unittest.TestCase):
    def test_snapshot_normalization_and_missing_stop_ack(self):
        import json
        rows = [dict(type='header', schema_version=1, epoch=1, begin_ns=0, end_ns=100,
                     root_tid=1, cpu_count=1, complete_hooks=True, clock='ns'),
                dict(type='cpu_start', cpu=0, ts_ns=10, tid=1, irq_depth=0),
                dict(type='event', ts_ns=20, cpu=0, seq=0, event='mode', tid=1,
                     other_tid=0, phase='user', error=False),
                dict(type='cpu_end', cpu=0, events=1, lost=0)]
        m, e = normalize('\n'.join(map(json.dumps, rows)), {})
        r = account(m, e)
        self.assertEqual(r['validity'], 'valid', r['invalid_reasons'])
        self.assertEqual(phases(r)['other_kernel'], 10)
        self.assertEqual(phases(r)['user'], 80)
        m, e = normalize('\n'.join(map(json.dumps, rows[:-1])), {})
        self.assertEqual(account(m, e)['validity'], 'invalid')


class Transport(unittest.TestCase):
    def test_roundtrip_and_truncated_archive(self):
        import contextlib
        import io
        import tempfile
        from transport import export, extract
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'source'; source.mkdir()
            (source / 'perf.data').write_bytes(bytes(range(256)))
            captured = io.StringIO()
            with contextlib.redirect_stdout(captured):
                export(source)
            extract(captured.getvalue(), root / 'recovered')
            self.assertEqual((root / 'recovered/perf.data').read_bytes(), bytes(range(256)))
            with self.assertRaises(ValueError):
                extract(captured.getvalue().replace('__BREAKDOWN_ARCHIVE_END__', ''), root / 'bad')

    def test_guest_archive_cannot_escape_destination(self):
        import base64
        import io
        import tarfile
        import tempfile
        from transport import extract
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w:gz') as tar:
            item = tarfile.TarInfo('../escaped'); item.size = 1
            tar.addfile(item, io.BytesIO(b'x'))
        serial = '__BREAKDOWN_ARCHIVE_BEGIN__\n' + base64.b64encode(archive.getvalue()).decode() + '\n__BREAKDOWN_ARCHIVE_END__\n'
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(ValueError):
                extract(serial, Path(temp) / 'out')
            self.assertFalse((Path(temp) / 'escaped').exists())


if __name__ == '__main__':
    unittest.main()
