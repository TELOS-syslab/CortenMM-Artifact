"""Independent offline oracle and online snapshot integrity checks."""
import copy
import json
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from account import account, PHASES
from corten_aggregate import summarize


def fixture():
    meta = dict(collector={'complete_hooks': True}, window={'begin_ns': 100, 'end_ns': 200},
                scope={'root_tid': 7, 'cpu_ids': [0]}, initial_tasks=[{'tid': 7, 'base': 'user'}],
                initial_cpus=[{'cpu': 0, 'tid': 7}])
    events = [dict(ts_ns=110, event='enter', cpu=0, tid=7, phase='mmap'),
              dict(ts_ns=120, event='enter', cpu=0, tid=7, phase='page_fault'),
              dict(ts_ns=130, event='irq_enter', cpu=0),
              dict(ts_ns=140, event='irq_exit', cpu=0),
              dict(ts_ns=140, event='exit', cpu=0, tid=7, phase='page_fault'),
              dict(ts_ns=150, event='switch', cpu=0, prev_tid=7, next_tid=None)]
    # Same transitions as the kernel pure-state regression. Values below are
    # collected independently by the offline event engine, not residual repair.
    reference = account(meta, events)
    cpu = dict(type='aggregate_cpu', cpu=0, exclusive=[10,20,10,0,0,0,0,10,0,0],
               inclusive=[10,40,20,0,0,0,0,10,0,0], entries=[0,1,1,0,0,0,0,0,0,0],
               failures=[0]*10, idle_ns=50, unrelated_ns=0, unscoped_irq_ns=0, invalid=0, events=6)
    rows = [dict(type='aggregate_header', schema_version=1, epoch=1, begin_ns=100,
                 end_ns=200, root_tid=7, cpu_count=1, complete_hooks=True,
                 start_rendezvous_complete=True, clock='fixture_ns', task_slots=65536), cpu,
            dict(type='aggregate_tasks', scoped_tasks=1, offcpu_ns=50, open_stack_entries=1)]
    return rows, reference


class Aggregate(unittest.TestCase):
    def parse(self, rows):
        return summarize('\n'.join(json.dumps(r) for r in rows), {'system':'fixture'})

    def test_online_core_fixture_matches_independent_raw_oracle(self):
        rows, expected = fixture()
        result = self.parse(rows)
        self.assertEqual(expected['validity'], 'valid')
        self.assertEqual(result['validity'], 'valid')
        for a, b in zip(result['phases'], expected['phases']):
            self.assertEqual(a, b)
        for key in ('active_cpu_ns', 'idle_cpu_ns', 'unrelated_cpu_ns', 'offcpu_ns', 'capacity_cpu_ns'):
            self.assertEqual(result['accounting'][key], expected['accounting'][key])

    def test_capacity_loss_and_bad_attestation_are_invalid(self):
        rows, _ = fixture()
        for mutation in ('capacity', 'collector', 'rendezvous', 'duplicate', 'inclusive'):
            test = copy.deepcopy(rows)
            if mutation == 'capacity': test[1]['idle_ns'] += 1
            elif mutation == 'collector': test[1]['invalid'] += 1
            elif mutation == 'rendezvous': test[0]['start_rendezvous_complete'] = False
            elif mutation == 'duplicate': test.append(copy.deepcopy(test[1]))
            else: test[1]['inclusive'][0] = 0
            self.assertEqual(self.parse(test)['validity'], 'invalid', mutation)

    def test_vector_corruption_and_missing_footer_rejected(self):
        rows, _ = fixture()
        rows[1]['exclusive'].pop()
        with self.assertRaises(ValueError): self.parse(rows)
        rows, _ = fixture()
        with self.assertRaises(ValueError): self.parse(rows[:-1])

if __name__ == '__main__': unittest.main()
