"""Small owned subprocess fixtures only; no QEMU or VM."""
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
import rss_owned_process as owned


class OwnershipTests(unittest.TestCase):
    def test_direct_child_identity_and_preexec_transition(self):
        root=owned.identity(os.getpid())
        proc=subprocess.Popen([sys.executable,'-c','import time;time.sleep(2)'],start_new_session=True,
            preexec_fn=owned.child_guard(os.getpid()))
        try:
            receipt=owned.capture_launch(proc,Path(sys.executable).resolve(),root,root)
            owned.verify_qemu(receipt)
            self.assertEqual(receipt['identity']['parent_pid'],os.getpid())
            self.assertTrue(owned.signal_identity(receipt['identity'],signal.SIGTERM))
            proc.wait(timeout=3)
            self.assertFalse(owned.matches(receipt['identity']))
        finally:
            if proc.poll()is None:proc.kill();proc.wait()

    def test_pid_reuse_and_foreign_lineage_never_signal(self):
        expected=dict(pid=123,start_ticks=10,process_group=123,session=123,kernel_boot_id='test')
        with patch.object(owned,'identity',return_value={**expected,'start_ticks':11}),patch.object(owned.os,'pidfd_open')as opened:
            with self.assertRaisesRegex(ValueError,'identity changed'):owned.signal_identity(expected,signal.SIGKILL)
            opened.assert_not_called()
        with self.assertRaisesRegex(ValueError,'outside'):owned.validate_lineage(expected,[dict(pid=124)])

    def test_verified_detached_child_fallback_after_runtime_exit(self):
        # Simulate the runtime exiting before cleaning its separately sessioned
        # child. It is a sleeping Python process, never a VM.
        with tempfile.TemporaryDirectory()as d:
            root=owned.identity(os.getpid());folder=Path(d)
            code="""import os,subprocess,sys,time,json
from pathlib import Path
import rss_owned_process as o
folder=Path(sys.argv[1]);root=json.loads(sys.argv[2]);me=o.identity(os.getpid());chain=o.ancestry(os.getpid())
p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'],start_new_session=True)
o.save(folder/'runtime-owner.json',dict(identity=me,root_runtime=root,lineage=chain))
o.save(folder/'launch-owner.json',o.capture_launch(p,Path(sys.executable).resolve(),root,me))
"""
            env=dict(os.environ,PYTHONPATH=str(Path(owned.__file__).parent))
            proc=subprocess.run([sys.executable,'-c',code,str(folder),json.dumps(root)],env=env,timeout=3)
            self.assertEqual(proc.returncode,0)
            launch=owned.read(folder/'launch-owner.json')
            try:
                proof=owned.cleanup_vm(folder,root)
                self.assertEqual(proof['status'],'verified_fallback_stopped')
                self.assertTrue(owned.wait_identity(launch['identity'],.1))
            finally:
                if owned.matches(launch['identity']):owned.signal_identity(launch['identity'],signal.SIGKILL)


if __name__=='__main__':unittest.main()
