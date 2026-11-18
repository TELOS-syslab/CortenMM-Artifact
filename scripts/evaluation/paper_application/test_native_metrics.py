"""Native format regression checks; these fixtures are not performance data."""
from collections import Counter
from contextlib import redirect_stdout
import copy
import io
import json
import os
import shlex
import time
import unittest
from unittest.mock import patch
import application_protocol as p
import application_summary as summary
import application_runtime as runtime

def native(job):
    n=job['actual_workers'];family=job['family']
    if family=='jvm':
        return ''.join(f'***TEST_START***: \nUsing {n} threads\nTime consumed: {v} ns\n***TEST_END***: \n' for v in [100,200,300,400,1000])
    if family=='metis':body=f'{n}, 1000\n'
    elif family=='dedup':body=f'[Result Summary] {n}, 3600.0\n'
    else:body=f'{n}: 0.1u 0.1s 1.0r throughput: 10\ntotal throughput: 3600.0 jobs/hour\n'
    prefix=('Using '+('ptmalloc' if job['allocator']=='pt' else 'tcmalloc')+'\n') if job['allocator'] else ''
    if family=='psearchy':prefix+=f'Created {n} directories in /benchmark/test_db\n'
    return prefix+'***TEST_START***\n'+body+'***TEST_END***\n'


class DesignTests(unittest.TestCase):
    def test_clock_source_cannot_echo_an_entire_output_marker(self):
        nonce = 'a' * 32
        for phase in ('pre', 'post'):
            code = p.clock_code(dict(guest_inputs=dict(files={})), dict(actual_workers=2), nonce, phase)
            compile(code, '<clock-producer>', 'exec')
            for name in ('INPUTS', 'CPUS', 'CLOCK_READY', 'CLOCK_GO', 'CLOCK_START', 'CLOCK_END'):
                # Terminal wrapping adds newlines but cannot turn these split
                # source literals into a contiguous native output marker.
                self.assertNotIn('APP_' + name + '_' + nonce + '_' + phase, code)

    def test_wrapped_command_echo_remains_a_rejected_duplicate(self):
        raw, journal = self.clock_delivery_fixture()
        echo = b'APP_INPUTS_test_pre "+json.dumps(actual,sort_keys=True),flush=True)\n'
        raw = echo + raw
        shifted = [dict(row, offset=row['offset'] + len(echo)) for row in journal]
        journal = [dict(offset=0, bytes=len(echo), monotonic_ns=0)] + shifted
        # The producer is corrected; the strict raw decoder must continue
        # rejecting the old ambiguous stream instead of filtering a marker.
        with self.assertRaises(ValueError):
            p.clock_review(raw, journal, 'test', 'pre', dict(guest_inputs=dict(files={})), 2)

    def test_guest_cpu_observation_survives_failed_affinity_check(self):
        code=p.clock_code(dict(guest_inputs=dict(files={})),dict(actual_workers=384),'test','pre')
        prefix=code.split('code=mmap.mmap',1)[0]
        for count,affinity in [(384,set(range(64))),(64,set(range(384)))]:
            output=io.StringIO()
            with patch('os.cpu_count',return_value=count),patch('os.sched_getaffinity',return_value=affinity),redirect_stdout(output):
                with self.assertRaises(AssertionError):exec(prefix,{})
            lines=output.getvalue().splitlines()
            observed=json.loads(next(x.split(' ',1)[1]for x in lines if x.startswith('APP_CPUS_test_pre ')))
            self.assertEqual(observed,dict(cpu_count=count,affinity=sorted(affinity)))
        with patch('os.cpu_count',return_value=384),patch('os.sched_getaffinity',return_value=set(range(384))),redirect_stdout(io.StringIO()):
            exec(prefix,{})

    def test_clock_replay_requires_the_complete_observed_cpu_mask(self):
        protocol=dict(guest_inputs=dict(files={}))
        def replay(cpus):
            first=('APP_INPUTS_test_pre {}\nAPP_CPUS_test_pre '+json.dumps(cpus)+
                   '\nAPP_CLOCK_READY_test_pre\nAPP_CLOCK_START_test_pre\n').encode()
            last=b'APP_CLOCK_END_test_pre cycles=2250000000 monotonic_ns=1000000000\n'
            journal=[dict(offset=0,bytes=len(first),monotonic_ns=10),
                     dict(offset=len(first),bytes=len(last),monotonic_ns=1000000010)]
            return p.clock_review(first+last,journal,'test','pre',protocol,2)
        self.assertEqual(replay(dict(cpu_count=2,affinity=[0,1]))['expected_tsc_hz'],2250000000)
        for cpus in [dict(cpu_count=2,affinity=[0]),dict(cpu_count=1,affinity=[0,1]),dict(cpu_count=2,affinity=[1,0])]:
            with self.assertRaises(ValueError):replay(cpus)

    def clock_delivery_fixture(self, cycles=2250000000, mono=1000000000):
        prelude = (b'APP_INPUTS_test_pre {}\nAPP_CPUS_test_pre '
                   b'{"cpu_count":2,"affinity":[0,1]}\nAPP_CLOCK_READY_test_pre\n')
        start = b'APP_CLOCK_START_test_pre\n'
        end = f'APP_CLOCK_END_test_pre cycles={cycles} monotonic_ns={mono}\n'.encode()
        # A fragmented numeric report finishes15ms after the END prefix starts.
        pieces = [(prelude, 1), (start[:1], 10), (start[1:], 1010),
                  (end[:1], 1000000010), (end[1:], 1015000010)]
        raw = b''; journal = []
        for data, at in pieces:
            journal.append(dict(offset=len(raw), bytes=len(data), monotonic_ns=at))
            raw += data
        return raw, journal

    def test_numeric_report_delivery_is_outside_the_host_clock_interval(self):
        raw, journal = self.clock_delivery_fixture()
        clock = p.clock_review(raw, journal, 'test', 'pre', dict(guest_inputs=dict(files={})), 2)
        self.assertEqual(clock['host_interval_ns'], 1000000000)
        self.assertEqual(clock['start_line_delivery_ns'], 1000)
        self.assertEqual(clock['end_report_delivery_ns'], 15000000)
        self.assertEqual(clock['host_marker_edge'], 'first byte of fixed START/END prefixes')
        self.assertFalse(clock['scale_correction_applied'])
        former_interval = journal[-1]['monotonic_ns'] - journal[2]['monotonic_ns']
        self.assertLess(2250000000/(former_interval*2.25), .99)

    def test_report_fragmentation_never_accepts_wrong_tsc_or_monotonic_scale(self):
        for cycles, mono in [(2295000000, 1000000000), (2250000000, 1020000000),
                             (2295000000, 1020000000)]:
            raw, journal = self.clock_delivery_fixture(cycles, mono)
            with self.subTest(cycles=cycles, mono=mono), self.assertRaises(ValueError):
                p.clock_review(raw, journal, 'test', 'pre', dict(guest_inputs=dict(files={})), 2)

    def test_clock_command_keeps_tty_input_for_the_acknowledgement(self):
        protocol=dict(guest_inputs=dict(files={"/tmp/input's name":123}))
        job=dict(actual_workers=2)
        command=runtime.clock_command(protocol,job,'test','pre')
        program,status=command.rsplit('; printf ',1)
        self.assertEqual(shlex.split(program),['python3','-c',p.clock_code(protocol,job,'test','pre')])
        self.assertIn('APP_CLOCK_RC_test_pre',status)
        self.assertTrue(command.endswith('\n'))

    def test_clock_go_is_sent_once_after_ready_and_raw_replay_checks_order(self):
        reader,writer=os.pipe()
        raw=b'';journal=[];result={}
        try:
            self.assertFalse(runtime.arm_clock(writer,raw,journal,result,'test','pre'))
            for phase in ('pre','post'):
                line=('APP_CLOCK_READY_test_'+phase+'\n').encode()
                journal.append(dict(offset=len(raw),bytes=len(line),monotonic_ns=time.monotonic_ns()));raw+=line
                self.assertTrue(runtime.arm_clock(writer,raw,journal,result,'test',phase))
                self.assertEqual(os.read(reader,1024),('APP_CLOCK_GO_test_'+phase+'\n').encode())
                self.assertFalse(runtime.arm_clock(writer,raw,journal,result,'test',phase))
                line=('APP_CLOCK_START_test_'+phase+'\n').encode()
                journal.append(dict(offset=len(raw),bytes=len(line),monotonic_ns=time.monotonic_ns()));raw+=line
            runtime.validate_clock_handshakes(raw,journal,'test',result['clock_handshakes'])
            for field,value in [('go_sent_monotonic_ns',0),('go_token','wrong\n'),('go_written_bytes',1),('ready_serial_end',0)]:
                broken=copy.deepcopy(result['clock_handshakes']);broken['pre'][field]=value
                with self.assertRaises(ValueError):runtime.validate_clock_handshakes(raw,journal,'test',broken)
        finally:
            os.close(reader);os.close(writer)

    def test_dedup_result_without_final_newline_keeps_native_value(self):
        for allocator in ('pt', 'tc'):
            job = next(row for row in p.jobs(True) if row['family'] == 'dedup'
                       and row['system'] == 'linux' and row['allocator'] == allocator
                       and row['actual_workers'] == 1)
            text = native(job).replace('3600.0\n***TEST_END***', '318.061***TEST_END***')
            result = p.native_metrics(text, job)
            self.assertEqual(result['launches'][0]['native_value'], 318.061)
            self.assertEqual(result['boot_value'], 318.061 / 60)
            self.assertEqual(result, p.native_metrics(text.replace('318.061***', '318.061\n***'), job))

    def test_inline_end_marker_does_not_hide_invalid_dedup_output(self):
        job = next(row for row in p.jobs(True) if row['family'] == 'dedup'
                   and row['system'] == 'linux' and row['allocator'] == 'pt'
                   and row['actual_workers'] == 1)
        text = native(job).replace('3600.0\n***TEST_END***', '318.061***TEST_END***')
        invalid = [text.replace('***TEST_START***', ''), text.replace('***TEST_END***', ''),
                   text + text, text.replace('318.061', '0'),
                   text.replace('[Result Summary] 1,', '[Result Summary] 2,'),
                   text.replace('318.061***', '318.061garbage***'), text + '\nkernel panic\n']
        for output in invalid:
            with self.assertRaises(ValueError):
                p.native_metrics(output, job)

    def test_exact1440_48_and_real_cells(self):
        rows=p.jobs();self.assertEqual((len(rows),len(p.jobs(True)),len(p.configurations())),(1440,48,24))
        self.assertEqual(len({x['id'] for x in rows}),1440)
        groups=Counter((x['family'],x['system'],x['allocator'],x['actual_workers']) for x in rows)
        self.assertEqual(len(groups),288);self.assertEqual(set(groups.values()),{5})
        self.assertEqual({x['actual_workers'] for x in p.jobs(True)},{1,384})
        self.assertEqual([x['actual_workers']for x in p.jobs(True)],[384]*24+[1]*24)
        self.assertTrue(all(x['allocator']=='pt' for x in rows if x['family']in ('dedup','psearchy') and x['system'] in ('corten-rw','corten-adv-vpa','corten-base')))
        self.assertEqual({x['memory_gib'] for x in rows if x['actual_workers']==384},{768})

    def test_original_commands_and_aliases(self):
        for job in p.jobs(True):
            self.assertIn('/test/corten_bench'+job['family']+'.sh',job['guest_command'])
            self.assertNotIn('breakdown',job['guest_command'])
            self.assertEqual(job['guest_command'],p.command(job))
        self.assertEqual(summary.CURRENT_PAPER_ALIAS['corten-adv-vpa'],'adv-vpa')
        self.assertEqual(summary.LEGACY_PAPER_ALIAS['corten-adv-vpa'],'corten-adv-dva')

    def test_native_all_families_and_allocator_counts(self):
        for job in p.jobs(True):
            result=p.native_metrics(native(job),job)
            self.assertEqual(len(result['launches']),5 if job['family']=='jvm' else 1)
            self.assertEqual(result['actual_workers'],job['actual_workers'])
            self.assertEqual(result['boot_value'],.0003 if job['family']=='jvm' else 60)

    def test_native_reject_missing_duplicate_wrong_count_failure(self):
        for job in p.jobs(True)[:24]:
            raw=native(job)
            n=job['actual_workers']
            for bad in [raw+raw,raw.replace('***TEST_END***','INCOMPLETE',1),raw+'Kernel panic\n',raw.replace(f' {n} threads',f' {n+1} threads').replace(f'{n}, 1000',f'{n+1}, 1000').replace(f'{n}, 3600',f'{n+1}, 3600').replace(f'{n}: 0.1u',f'{n+1}: 0.1u')]:
                if bad==raw:continue
                with self.subTest(family=job['family']),self.assertRaises(ValueError):p.native_metrics(bad,job)
            self.assertEqual(p.native_metrics(raw.replace('\n','\r\r\n'),job),p.native_metrics(raw,job))


if __name__ == '__main__':
    unittest.main()
