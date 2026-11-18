"""Source-only RSS protocol fixtures; tiny processes, never a benchmark VM."""
import argparse
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import rss_owned_process as owned
import rss_paper_protocol as rules
import rss_paper_matrix as matrix
import summarize_rss_paper as summary


class RSSProtocolTests(unittest.TestCase):
    def test_fixed_ten_boot_rotation_and_no_feature_drift(self):
        p=rules.design();rules.validate_plan(p)
        self.assertEqual(len(p['trials']),10)
        self.assertEqual(len(p['functional_gates']),2)
        self.assertEqual({x['repeat']for x in p['trials']},set(range(1,6)))
        for app in rules.APPS:
            trials=[x for x in p['trials']if x['workload']==app]
            self.assertEqual([x['order_offset']for x in trials],list(range(5)))
        p['interval_ms']=1
        with self.assertRaisesRegex(ValueError,'policy differs'):rules.validate_plan(p)

    def test_native_output_requires_real_worker_result_and_positive_rate(self):
        self.assertEqual(summary.native_rate('[Result Summary]64, 123.456','dedup'),123.456)
        self.assertEqual(summary.native_rate('64: 1.00u 2.00s 3.00r 0i 0o throughput: 4.0 jobs/hour/core\ntotal throughput: 123.45 jobs/hour\n','psearchy'),123.45)
        for text,app in [('[Result Summary]63, 1','dedup'),('[Result Summary]64, 0','dedup'),
                         ('3: 1.00u 1.00s 1.00r throughput: 1\ntotal throughput: 1 jobs/hour','psearchy'),
                         ('total throughput: 12 jobs/hour','psearchy')]:
            with self.assertRaises(ValueError):summary.native_rate(text,app)

    def test_zero_launch_checkpoint_and_retained_failure_never_retries(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);protocol=root/'template.json';p=rules.design();p['kind']='rss_paper_matrix_template'
            owned.save(protocol,p);args=argparse.Namespace(output=root/'matrix',protocol=protocol,purpose='functional',max_trials=0)
            with patch.object(rules,'verify_bindings'),patch.object(matrix.subprocess,'Popen')as launch:
                self.assertEqual(matrix.run(args),3);launch.assert_not_called()
                state=owned.read(args.output/'matrix.json');self.assertEqual(state['status'],'checkpoint')
                state['trials'][0].update(status='failed',attempts=[dict(status='failed')]);owned.save(args.output/'matrix.json',state)
                with self.assertRaisesRegex(ValueError,'automatic retry'):matrix.run(args)
                launch.assert_not_called()
            self.assertEqual(len(list((args.output/'invocations').glob('*.json'))),2)
            self.assertEqual(owned.read(args.output/'matrix.json')['trials'][0]['attempts'],[dict(status='failed')])

    def test_checkpoint_revalidates_all_previous_passes_before_selecting_work(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);protocol=root/'template.json';p=rules.design();p['kind']='rss_paper_matrix_template';owned.save(protocol,p)
            args=argparse.Namespace(output=root/'matrix',protocol=protocol,purpose='functional',max_trials=0)
            with patch.object(rules,'verify_bindings'),patch.object(matrix.subprocess,'Popen')as launch:
                self.assertEqual(matrix.run(args),3)
                state=owned.read(args.output/'matrix.json')
                for trial in state['trials']:trial.update(status='passed',attempts=[dict(status='passed')])
                owned.save(args.output/'matrix.json',state)
                with patch.object(matrix,'validate_retained',side_effect=[{},ValueError('changed raw bytes')])as verify:
                    with self.assertRaisesRegex(ValueError,'changed raw'):matrix.run(args)
                    self.assertEqual(verify.call_count,2)
                launch.assert_not_called()

    def test_complete_label_does_not_accept_missing_boot(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);protocol=root/'template.json';p=rules.design();p['kind']='rss_paper_matrix_template';owned.save(protocol,p)
            ledger=root/'matrix.json';owned.save(ledger,dict(kind=rules.EVIDENCE_TYPE,purpose='functional',status='complete',
                protocol=owned.item(protocol),trials=rules.trials('functional')[:1]))
            with patch.object(rules,'verify_bindings'):
                with self.assertRaisesRegex(ValueError,'dropped'):summary.verify_matrix(ledger,'functional')

    def fixture(self,root,orphan_exit=None):
        output=root/'process'
        code="import time; print('[Result Summary]64, 123.456',flush=True);time.sleep(.30)"
        if orphan_exit is not None:
            code="import os,time;print('[Result Summary]64, 123.456',flush=True)\npid=os.fork()\nif pid:os._exit(0)\ntime.sleep(.30);os._exit("+str(orphan_exit)+")"
        command=[sys.executable,'-B',str(Path(__file__).with_name('collect_rss.py')),'--output',str(output),
            '--workload-id','dedup-pt','--threads','64','--system-label','linux','--boot-run-id','fixture',
            '--full-descendants','--interval-ms','20','--timeout','1800','--',sys.executable,'-c',code]
        run=subprocess.run(command,capture_output=True,text=True,timeout=5)
        self.assertEqual(run.returncode,0 if orphan_exit is None else 1,run.stderr)
        r=owned.read(output/'summary.json');binary='/benchmark/bin/dedup/dedup'
        native=[binary,'-c','-p','-v','-t','64','-i','/root/800MB.txt','-o','/test/output.dat.ddp']
        # Fixture identities are openly synthetic native-path aliases. Only
        # small host Python processes run; these temporary files are not data.
        r['program']['path']=binary;r['command']=native
        events=summary.jsonlines(output/'process-events.jsonl')
        for event in events:
            if event['event']=='root_started':event['command']=native
        (output/'process-events.jsonl').write_text(''.join(json.dumps(x)+'\n'for x in events))
        for bound in r['artifacts']:
            f=output/bound['path'];bound.update(bytes=f.stat().st_size,sha256=owned.item(f)['sha256'])
        owned.save(output/'summary.json',r)
        owned.save(output/'workload.json',dict(allocator='pt',sampling='status',threads=64,repeat=1,
            order_iteration=0,guest_cpus=64,order=['pt','tc'],modes=['none','status'],
            binary=dict(path=binary,sha256=r['program']['sha256'])))
        return output,r

    def test_raw_lifetime_and_peak_recompute_reject_arithmetic_and_exit_alias(self):
        with tempfile.TemporaryDirectory()as d:
            output,r=self.fixture(Path(d));trial=rules.trials()[0];p=rules.design()
            result=summary.verify_process(output,p,trial,'pt','status',r['guest_boot_id'])
            self.assertGreater(result['peak_rss_bytes'],0);self.assertGreaterEqual(r['nonempty_samples'],10)
            r['sampled_peak_sum_rss_bytes']+=1024;owned.save(output/'summary.json',r)
            with self.assertRaisesRegex(ValueError,'peak differs'):summary.verify_process(output,p,trial,'pt','status',r['guest_boot_id'])
            r['sampled_peak_sum_rss_bytes']-=1024;r['exit_status']=1;owned.save(output/'summary.json',r)
            with self.assertRaisesRegex(ValueError,'successful complete'):summary.verify_process(output,p,trial,'pt','status',r['guest_boot_id'])

    def test_rehashed_sample_tamper_is_still_recomputed(self):
        with tempfile.TemporaryDirectory()as d:
            output,r=self.fixture(Path(d));samples=summary.jsonlines(output/'samples.jsonl')
            row=next(x for x in samples if x['sum_rss_bytes']is not None);row['sum_rss_bytes']+=1024
            (output/'samples.jsonl').write_text(''.join(json.dumps(x)+'\n'for x in samples))
            bound=next(x for x in r['artifacts']if x['path']=='samples.jsonl')
            bound.update(bytes=(output/'samples.jsonl').stat().st_size,sha256=owned.item(output/'samples.jsonl')['sha256'])
            owned.save(output/'summary.json',r)
            with self.assertRaisesRegex(ValueError,'arithmetic differs'):
                summary.verify_process(output,rules.design(),rules.trials()[0],'pt','status',r['guest_boot_id'])

    def test_saved_pass_cannot_hide_observed_orphan_exit7(self):
        with tempfile.TemporaryDirectory()as d:
            output,r=self.fixture(Path(d),orphan_exit=7)
            self.assertEqual(r['exit_status'],0);self.assertEqual(r['status'],'failed')
            r['status']='passed';owned.save(output/'summary.json',r)
            with self.assertRaisesRegex(ValueError,'descendant exited nonzero'):
                summary.verify_process(output,rules.design(),rules.trials()[0],'pt','status',r['guest_boot_id'])

    def test_prepare_only_forwards_context_and_keeps_old_mode_opt_in(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);context=root/'context.json';owned.save(context,dict(fixture=True))
            p=rules.design();p.update(helpers=rules.helpers(),context=owned.item(context),
                python_executable=str(Path(sys.executable).resolve()),
                inputs={k:dict(path=str(root/k),sha256='fixture')for k in ['kernel','archive','benchmark_disk']})
            output=root/'full';command=rules.argv(p,rules.trials()[0],output)+['--prepare-only']
            result=subprocess.run(command,capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(owned.read(output/'invocation.json'),rules.transport_argv(p,output))
            self.assertEqual((output/'guest.sh').read_text(),rules.guest_script())
            old=root/'old';command=[sys.executable,str(Path(__file__).with_name('run_memory_rss.py')),
                '--system','linux','--workload','dedup','--output',str(old),'--prepare-only']
            result=subprocess.run(command,capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertNotIn('--owned-linux-rss',owned.read(old/'invocation.json'))
            self.assertNotIn('collect_rss_tree.py',' '.join(owned.read(old/'invocation.json')))


if __name__=='__main__':unittest.main()
