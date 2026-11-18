"""Control-path tests: no QEMU, guest process or kernel build is launched."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import matrix


def config():
    artifact = dict(path='/immutable/artifact',sha256='a'*64)
    return dict(environment_label='fixture',provenance={'source':'test'},benchmark_disk=artifact,
                systems={'linux':dict(kernel=artifact,archive=artifact),
                         'adv':dict(disabled_iso=artifact,enabled_iso=artifact),
                         'rw':dict(disabled_iso=artifact,enabled_iso=artifact)})


class Matrix(unittest.TestCase):
    def test_paper_threads_and_complete_rotating_matrix(self):
        threads=matrix.paper_threads(matrix.ROOT/'migration/paper-targets.csv')
        self.assertEqual(threads,[1,2,4,8,16,32,64,128,192,256,320,384])
        p=matrix.make_plan(config(),threads,['main','breakdown','overhead'],5,
                           ['linux','adv','rw'],matrix.WORKLOADS,20)
        self.assertEqual(len(p['jobs']),840)
        self.assertEqual(len({j['id'] for j in p['jobs']}),840)
        for job in p['jobs']:
            self.assertEqual(job['threads'],job['cpus'])
            if job['purpose']=='main': self.assertEqual(job['collector_state'],'disabled')
            if job['system']=='linux': self.assertNotEqual(job['collector_state'],'inactive')
        orders=[[j['system'] for j in p['jobs'] if j['purpose']=='main' and j['threads']==1 and j['repetition']==r]
                for r in [1,2]]
        self.assertEqual(orders,[['linux','adv','rw'],['adv','rw','linux']])

    def test_invocation_selects_disabled_iso_and_no_collector(self):
        cfg=config()
        cfg['systems']['adv']['disabled_iso']=dict(path='/feature-disabled.iso',sha256='b'*64)
        job=matrix.make_plan(cfg,[64],['main'],1,['adv'],['jvm'],20)['jobs'][0]
        argv=matrix.invocation(job,cfg,Path('/guest.sh'),Path('/fresh'))
        self.assertIn('/feature-disabled.iso',argv)
        self.assertIn('--skip-summary',argv)
        script=matrix.guest_script(job,cfg)
        self.assertIn('--collector-state disabled',script)
        self.assertIn('--jvm-launches 1',script)
        self.assertIn('--jvm-min-samples 0',script)

    def test_failed_attempt_is_preserved_retry_is_fresh_and_success_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/'artifact';source.write_text('immutable')
            cfg=config()
            spec=dict(path=str(source),sha256=matrix.digest(source))
            cfg['benchmark_disk']=spec
            cfg['systems']['linux']=dict(kernel=spec,archive=spec)
            plan=matrix.make_plan(cfg,[1],['main'],1,['linux'],['jvm'],1)
            matrix.write_json(root/'plan.json',plan)
            (root/'plan.sha256').write_text(matrix.digest(root/'plan.json'))
            class Result: returncode=0
            with patch.object(matrix.subprocess,'run',return_value=Result()) as launch, contextlib.redirect_stdout(io.StringIO()):
                with patch.object(matrix,'validate_run',return_value=['missing data']):
                    self.assertEqual(matrix.execute(root),2)
                with self.assertRaisesRegex(ValueError,'prior failed'):
                    matrix.execute(root)
                with patch.object(matrix,'validate_run',return_value=[]):
                    self.assertEqual(matrix.execute(root,retry=True),0)
                    self.assertEqual(matrix.execute(root),0)
                self.assertEqual(launch.call_count,2)
            attempts=list((root/'jobs'/plan['jobs'][0]['id']).glob('attempt-*'))
            self.assertEqual(len(attempts),2)
            source.write_text('changed')
            with self.assertRaisesRegex(ValueError,'Artifact changed'): matrix.execute(root)

    def test_plan_tampering_is_rejected_before_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            matrix.write_json(root/'plan.json',{'artifacts':{},'jobs':[]})
            (root/'plan.sha256').write_text('0'*64)
            with self.assertRaisesRegex(ValueError,'plan changed'): matrix.execute(root)


if __name__=='__main__':unittest.main()
