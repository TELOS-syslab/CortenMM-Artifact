#!/usr/bin/env python3
"""Small local process fixtures; no containers, guest OS, builds or network."""
import copy
import importlib.util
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

HERE=Path(__file__).resolve().parent
SPEC=importlib.util.spec_from_file_location('entry_parent_fixture',HERE/'in_container_parent.py')
parent=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(parent)


def wait_for(predicate,seconds=10):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        value=predicate()
        if value:return value
        time.sleep(.02)
    raise AssertionError('Bounded fixture condition did not occur')


def read_receipt(path,status=None):
    try:row=json.loads(path.read_text())
    except (FileNotFoundError,json.JSONDecodeError):return None
    return row if status is None or row['status']==status else None


def gone_or_zombie(pid):
    try:return Path(f'/proc/{pid}/stat').read_text().rsplit(') ',1)[1].split()[0]=='Z'
    except (FileNotFoundError,ProcessLookupError):return True


class ContainerParentTests(unittest.TestCase):
    def launch(self,directory,code,*arguments,extra=()):
        receipt=directory/'launch.json'
        argv=[sys.executable,'-B',str(HERE/'in_container_parent.py'),'--receipt',str(receipt),*extra,'--',
            sys.executable,'-B','-c',code,*arguments]
        process=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        return process,receipt,argv

    def close(self,process):
        if process.poll()is None:
            process.terminate()
            try:process.wait(timeout=10)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
        for stream in [process.stdout,process.stderr]:
            if stream is not None:stream.close()

    def test_only_entry_launcher_allows_parent_zero(self):
        launcher=parent.identity(os.getpid());launcher['parent_pid']=0
        parent.validate_launcher(launcher)
        child=copy.deepcopy(launcher);child.update(pid=991,parent_pid=launcher['pid'],session=991,process_group=991)
        parent.validate_child(child,launcher)
        child['parent_pid']=0
        with self.assertRaisesRegex(parent.LaunchError,'positive-parent'):parent.validate_child(child,launcher)

    def test_child_identity_and_original_frozen_owner_contract(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary)
            code="""import json,os,subprocess,sys
sys.path.insert(0,sys.argv[1]);import owned_process as owned
wrapper=owned.identity(os.getpid())
p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'],start_new_session=True,preexec_fn=owned.parent_death_guard(os.getpid()))
try:
 owner=owned.owned(p,sys.executable,wrapper);owned.validate_owner(owner)
 print(json.dumps(dict(wrapper=wrapper,owner=owner)),flush=True)
finally:
 owned.terminate(owner,grace=1);p.wait(timeout=2)
"""
            process,receipt,argv=self.launch(directory,code,str(HERE))
            try:
                out,err=process.communicate(timeout=15);self.assertEqual((process.returncode,err),(0,''))
                observed=json.loads(out);row=read_receipt(receipt)
                self.assertEqual(row['argv'],argv[argv.index('--')+1:])
                self.assertEqual(row['child']['status'],'live_identity_verified')
                self.assertEqual(row['child']['identity'],observed['wrapper'])
                self.assertEqual(observed['wrapper']['parent_pid'],row['launcher']['pid'])
                self.assertGreater(observed['wrapper']['parent_pid'],0)
                self.assertEqual(row['child']['identity']['session'],row['popen_pid'])
                self.assertEqual(row['child_returncode'],0);self.assertFalse(row['evaluation_admission'])
            finally:self.close(process)

    def test_literal_argv_and_nonzero_child_exit_are_preserved(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary);literal='$(touch '+str(directory/'never-created')+')'
            process,receipt,argv=self.launch(directory,"import json,sys,time;print(json.dumps(sys.argv[1:]));time.sleep(.1);sys.exit(7)",literal)
            try:
                out,err=process.communicate(timeout=10);self.assertEqual((process.returncode,err),(7,''))
                row=read_receipt(receipt);self.assertEqual(json.loads(out),[literal])
                self.assertEqual(row['child_returncode'],7);self.assertEqual(row['launcher_exitcode'],7)
                self.assertEqual(row['status'],'completed');self.assertFalse((directory/'never-created').exists())
                self.assertEqual(row['argv'],argv[argv.index('--')+1:])
            finally:self.close(process)

    def test_sigterm_is_forwarded_only_to_verified_child(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary);ready=directory/'ready'
            unrelated=subprocess.Popen([sys.executable,'-c','import time;time.sleep(30)'])
            code="import pathlib,signal,sys,time;signal.signal(signal.SIGTERM,lambda s,f:sys.exit(17));pathlib.Path(sys.argv[1]).write_text('ready');time.sleep(30)"
            process,receipt,_=self.launch(directory,code,str(ready))
            try:
                wait_for(lambda:ready.exists()and read_receipt(receipt,'running'))
                process.send_signal(signal.SIGTERM);out,err=process.communicate(timeout=10)
                self.assertEqual((process.returncode,out,err),(17,'',''));self.assertIsNone(unrelated.poll())
                row=read_receipt(receipt);self.assertEqual(row['child_returncode'],17)
                self.assertEqual([r['signal']for r in row['received_signals']],[15])
                self.assertEqual([(r['signal'],r['sent'])for r in row['forwarded_signals']],[(15,True)])
            finally:
                self.close(process);unrelated.terminate();unrelated.wait(timeout=5)

    def test_sigterm_child_status_maps_to143(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary);ready=directory/'ready'
            process,receipt,_=self.launch(directory,"import pathlib,sys,time;pathlib.Path(sys.argv[1]).write_text('ready');time.sleep(30)",str(ready))
            try:
                wait_for(lambda:ready.exists()and read_receipt(receipt,'running'))
                process.terminate();out,err=process.communicate(timeout=10)
                self.assertEqual((process.returncode,out,err),(143,'',''))
                self.assertEqual(read_receipt(receipt)['child_returncode'],-signal.SIGTERM)
            finally:self.close(process)

    def test_parent_death_kills_exact_direct_child(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary);ready=directory/'ready'
            process,receipt,_=self.launch(directory,"import pathlib,sys,time;pathlib.Path(sys.argv[1]).write_text('ready');time.sleep(30)",str(ready))
            try:
                row=wait_for(lambda:ready.exists()and read_receipt(receipt,'running'))
                pid=row['child']['identity']['pid'];process.kill();process.wait(timeout=5)
                wait_for(lambda:gone_or_zombie(pid))
                self.assertEqual(row['parent_death_signal'],9)
                self.assertEqual(read_receipt(receipt)['status'],'running')
            finally:self.close(process)

    def test_bounded_grace_kills_only_bound_unresponsive_child(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary);ready=directory/'ready'
            code="import pathlib,signal,sys,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);pathlib.Path(sys.argv[1]).write_text('ready');time.sleep(30)"
            process,receipt,_=self.launch(directory,code,str(ready),extra=['--grace-seconds','0.1'])
            try:
                wait_for(lambda:ready.exists()and read_receipt(receipt,'running'))
                process.terminate();out,err=process.communicate(timeout=10)
                self.assertEqual((process.returncode,out,err),(137,'',''))
                row=read_receipt(receipt);self.assertEqual(row['child_returncode'],-signal.SIGKILL)
                self.assertEqual(row['forced_cleanup']['signal'],9);self.assertTrue(row['forced_cleanup']['sent'])
                self.assertEqual([(r['signal'],r['sent'])for r in row['forwarded_signals']],[(15,True)])
            finally:self.close(process)

    def test_forwarding_rejects_changed_start_before_any_signal(self):
        launcher=parent.identity(os.getpid());child=copy.deepcopy(launcher)
        child.update(pid=891,parent_pid=launcher['pid'],session=891,process_group=891)
        changed=dict(child,start_ticks=child['start_ticks']+1)
        with patch.object(parent,'identity',side_effect=[launcher,changed]),patch.object(signal,'pidfd_send_signal')as send:
            with self.assertRaisesRegex(parent.LaunchError,'changed'):parent.forward(10,child,launcher,signal.SIGTERM)
            send.assert_not_called()

    def test_fast_terminal_child_is_qualified_without_signal(self):
        launcher=parent.identity(os.getpid());process=subprocess.Popen([sys.executable,'-c','raise SystemExit(9)'])
        try:
            with patch.object(parent,'identity',side_effect=FileNotFoundError()),patch.object(signal,'pidfd_send_signal')as send:
                proof,descriptor,code=parent.capture_child(process,launcher,str(Path(sys.executable).resolve()))
            self.assertEqual((descriptor,code),(None,9));self.assertEqual(proof['status'],'completed_before_full_identity')
            self.assertIn('no live executable/start/session claim',proof['qualification']);send.assert_not_called()
        finally:process.wait(timeout=5)

    def test_still_live_missing_identity_rejects_without_signal(self):
        launcher=parent.identity(os.getpid());process=subprocess.Popen([sys.executable,'-c','import time;time.sleep(10)'])
        try:
            with patch.object(parent,'identity',side_effect=FileNotFoundError()),patch.object(signal,'pidfd_send_signal')as send:
                with self.assertRaisesRegex(parent.LaunchError,'Still-live child'):parent.capture_child(process,launcher,str(Path(sys.executable).resolve()))
                send.assert_not_called()
        finally:process.terminate();process.wait(timeout=5)

    def test_receipt_overwrite_and_missing_program_reject_before_popen(self):
        with tempfile.TemporaryDirectory()as temporary:
            directory=Path(temporary);receipt=directory/'exists.json';receipt.write_text('keep')
            with patch.object(subprocess,'Popen')as start:
                with self.assertRaisesRegex(parent.LaunchError,'existing'):parent.launch([sys.executable],receipt)
                with self.assertRaisesRegex(parent.LaunchError,'unavailable'):parent.launch(['no-such-executable-for-parent-fixture'],directory/'fresh.json')
                start.assert_not_called()
            self.assertEqual(receipt.read_text(),'keep');self.assertFalse((directory/'fresh.json').exists())


if __name__=='__main__':unittest.main()
