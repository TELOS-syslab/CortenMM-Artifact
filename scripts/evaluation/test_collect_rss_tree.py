"""Real small Linux subprocess fixtures; no VM or benchmark payload."""
import argparse
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import collect_rss_tree as tree


class FullDescendantTests(unittest.TestCase):
    def collect(self,root,code,extra=()):
        output=root/'result'
        argv=[sys.executable,'-B',str(Path(__file__).with_name('collect_rss.py')),'--output',str(output),'--workload-id','fixture','--proc-profile','linux','--full-descendants','--interval-ms','5','--timeout','3',*extra,'--',sys.executable,'-c',code]
        run=subprocess.run(argv,capture_output=True,text=True,timeout=8)
        return run,json.loads((output/'summary.json').read_text()),output

    def test_orphan_lifetime_extends_beyond_root_exit(self):
        code="import os,time\npid=os.fork()\nif pid: os._exit(0)\nx=bytearray(4*1024*1024);time.sleep(.15);print('orphan finished',flush=True)"
        with tempfile.TemporaryDirectory()as d:
            run,r,p=self.collect(Path(d),code)
            self.assertEqual(run.returncode,0,run.stderr)
            self.assertTrue(r['all_descendants_reaped'])
            self.assertEqual(len(r['reaped_processes']),2)
            self.assertIn('orphan finished',(p/'stdout').read_text())
            events=[json.loads(x)for x in(p/'process-events.jsonl').read_text().splitlines()]
            exited=[x for x in events if x['event']=='owned_process_reaped']
            root_exit=next(x['monotonic_ns']for x in exited if x['identity']['pid']==r['root_identity']['pid'])
            samples=[json.loads(x)for x in(p/'samples.jsonl').read_text().splitlines()]
            self.assertTrue(any(x['monotonic_ns']>root_exit and x['sum_rss_bytes']is not None for x in samples))

    def test_double_fork_and_unsampled_control_reap_all(self):
        code="import os,time\npid=os.fork()\nif pid: os._exit(0)\npid=os.fork()\nif pid: os._exit(0)\ntime.sleep(.1)"
        with tempfile.TemporaryDirectory()as d:
            run,r,p=self.collect(Path(d),code,('--no-sampling',))
            self.assertEqual(run.returncode,0,run.stderr)
            self.assertTrue(r['all_descendants_reaped'])
            self.assertEqual(len(r['reaped_processes']),3)
            self.assertEqual(r['samples'],0)
            self.assertIsNone(r['sampled_peak_sum_rss_bytes'])

    def test_quiet_orphan_nonzero_exit_blocks_success_even_when_root_zero(self):
        code="import os,time\npid=os.fork()\nif pid: os._exit(0)\ntime.sleep(.08);os._exit(7)"
        with tempfile.TemporaryDirectory()as d:
            run,r,p=self.collect(Path(d),code)
            self.assertNotEqual(run.returncode,0)
            self.assertEqual(r['exit_status'],0)
            self.assertEqual(r['status'],'failed')
            self.assertTrue(r['all_descendants_reaped'])
            self.assertEqual(sorted(x['exit_code']for x in r['reaped_processes']),[0,7])
            self.assertEqual((p/'stderr').read_bytes(),b'')

    def test_SIGTERM_cleans_owned_workload_and_descendant(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);ids=root/'ids';output=root/'result'
            code="import os,time,json\npid=os.fork()\nif pid:\n open("+repr(str(ids))+",'w').write(json.dumps([os.getpid(),pid]))\n time.sleep(30)\nelse: time.sleep(30)"
            argv=[sys.executable,'-B',str(Path(__file__).with_name('collect_rss.py')),'--output',str(output),'--workload-id','fixture','--full-descendants','--interval-ms','5','--timeout','35','--',sys.executable,'-c',code]
            proc=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                deadline=time.monotonic()+3
                while not ids.exists()and time.monotonic()<deadline:time.sleep(.01)
                self.assertTrue(ids.exists())
                pids=json.loads(ids.read_text());identities={p:tree.identity(p)['start_ticks']for p in pids}
                proc.send_signal(signal.SIGTERM);out,err=proc.communicate(timeout=8)
                r=json.loads((output/'summary.json').read_text())
                self.assertNotEqual(proc.returncode,0)
                self.assertEqual(r['interrupted_signal'],signal.SIGTERM)
                self.assertTrue(r['all_descendants_reaped'])
                for pid,start in identities.items():
                    try:actual=tree.identity(pid)
                    except FileNotFoundError:continue
                    self.assertNotEqual(actual['start_ticks'],start,'Owned descendant survived interruption')
            finally:
                if proc.poll()is None:proc.kill();proc.wait()

    def test_unsampled_control_has_no_periodic_ownership_or_RSS_scan(self):
        with tempfile.TemporaryDirectory()as d:
            args=argparse.Namespace(output=Path(d)/'result',proc_profile='linux',smaps_rollup=False,
                workload_id='fixture',system_label='linux',boot_run_id='fixture',threads=1,
                interval_ms=5,timeout=1,no_sampling=True)
            with patch.object(tree.OwnedTree,'discover',side_effect=AssertionError('Control scanned ownership')):
                self.assertEqual(tree.collect(args,[sys.executable,'-c','import time;time.sleep(.03)']),0)

    def test_reused_pid_is_never_signaled(self):
        owner=object.__new__(tree.OwnedTree);owner.events=io.StringIO();row={'pid':123,'start_ticks':10};owner.known={(123,10):row}
        with patch.object(tree.os,'pidfd_open',return_value=9),patch.object(tree,'identity',return_value={'pid':123,'start_ticks':11}),patch.object(tree.signal,'pidfd_send_signal')as sent,patch.object(tree.os,'close'):
            owner.signal_owned(row,signal.SIGTERM);sent.assert_not_called()


if __name__=='__main__':unittest.main()
