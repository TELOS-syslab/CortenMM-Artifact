"""Tiny source fixtures for actual image and explicit firmware joins; no container."""
import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch
import rss_execution_context as execution
import rss_owned_process as owned


class ContextTests(unittest.TestCase):
    def fixture(self,root):
        data=root/'qemu-data';data.mkdir();(data/'bios.bin').write_bytes(b'fixture-seabios')
        (data/'vgarom.bin').write_bytes(b'fixture-vgarom');(data/'bios-alias.bin').symlink_to('bios.bin')
        inv=root/'inventory.json';owned.save(inv,execution.inventory(data))
        inspection=root/'podman-inspect.json'
        owned.save(inspection,[dict(Id='a'*64,Image='sha256:'+'b'*64,Name='fixture-readonly',
            HostConfig=dict(ReadonlyRootfs=True),State=dict(Running=True,Pid=123))])
        context=root/'context.json';owned.save(context,dict(container_image=dict(id='sha256:'+'b'*64,inspect=owned.item(inspection)),
            firmware=dict(bios=owned.item(data/'bios.bin'),data_inventory=owned.item(inv))))
        env=root/'containerenv';env.write_text('engine="podman-5"\nname="fixture-readonly"\nid="'+'a'*64+'"\nimageid="'+'b'*64+'"\n')
        return context,env,data,inspection

    def test_runtime_join_requires_real_ids_readonly_root_and_preserves_raw(self):
        with tempfile.TemporaryDirectory()as d:
            context,env,data,inspection=self.fixture(Path(d))
            with patch.object(execution.os,'statvfs',return_value=SimpleNamespace(f_flag=os.ST_RDONLY)):
                proof=execution.capture(context,env)
            self.assertEqual(proof['containerenv_raw'],env.read_text())
            self.assertTrue(execution.verify_saved(proof,owned.item(context)))
            with patch.object(execution.os,'statvfs',return_value=SimpleNamespace(f_flag=0)):
                with self.assertRaisesRegex(ValueError,'writable'):execution.capture(context,env)
            proof['containerenv_raw']=proof['containerenv_raw'].replace('a'*64,'c'*64)
            with self.assertRaisesRegex(ValueError,'join differs'):execution.verify_saved(proof,owned.item(context))

    def test_default_reads_actual_podman_run_containerenv_path(self):
        with tempfile.TemporaryDirectory()as d:
            context,env,data,inspection=self.fixture(Path(d));original=Path.read_text;seen=[]
            def read_text(path,*args,**kwargs):
                if path==Path('/run/.containerenv'):
                    seen.append(str(path));return original(env,*args,**kwargs)
                return original(path,*args,**kwargs)
            with patch.object(Path,'read_text',new=read_text),patch.object(execution.os,'statvfs',return_value=SimpleNamespace(f_flag=os.ST_RDONLY)):
                proof=execution.capture(context)
            self.assertEqual(seen,['/run/.containerenv'])
            self.assertEqual(proof['container_id'],'a'*64)
            self.assertTrue(execution.verify_saved(proof,owned.item(context)))

    def test_readonly_inspect_and_actual_container_identity_are_required(self):
        with tempfile.TemporaryDirectory()as d:
            context,env,data,inspection=self.fixture(Path(d));record=owned.read(inspection)
            record[0]['HostConfig']['ReadonlyRootfs']=False;owned.save(inspection,record)
            c=owned.read(context);c['container_image']['inspect']=owned.item(inspection);owned.save(context,c)
            with self.assertRaisesRegex(ValueError,'read-only'):execution.validate_context(c)
            record[0]['HostConfig']['ReadonlyRootfs']=True;owned.save(inspection,record)
            c['container_image']['inspect']=owned.item(inspection);owned.save(context,c)
            env.write_text(env.read_text().replace('a'*64,'c'*64))
            with patch.object(execution.os,'statvfs',return_value=SimpleNamespace(f_flag=os.ST_RDONLY)):
                with self.assertRaisesRegex(ValueError,'does not match'):execution.capture(context,env)

    def test_sidecar_firmware_bytes_and_directory_membership_are_rechecked(self):
        with tempfile.TemporaryDirectory()as d:
            context,env,data,inspection=self.fixture(Path(d));c=owned.read(context)
            execution.validate_context(c)
            (data/'vgarom.bin').write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'datadir bytes'):execution.validate_context(c)
            (data/'vgarom.bin').write_bytes(b'fixture-vgarom');(data/'extra.rom').write_bytes(b'new')
            with self.assertRaisesRegex(ValueError,'membership changed'):execution.validate_context(c)

    def test_linux_launcher_default_is_unchanged_and_firmware_is_explicit_opt_in(self):
        with tempfile.TemporaryDirectory()as d:
            root=Path(d);data=root/'data';data.mkdir();bios=data/'bios.bin';bios.write_bytes(b'fixture')
            for name in ['kernel','archive','disk']:(root/name).write_bytes(b'fixture')
            fake=root/'fake-qemu';fake.write_text('#!'+sys.executable+'\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n');fake.chmod(0o755)
            script=Path(__file__).resolve().parents[1]/'step_by_step_scripts/start_linux.sh'
            env=dict(os.environ,QEMU=str(fake),LINUX_KERNEL=str(root/'kernel'),ARTIFACT_INITRAMFS=str(root/'archive'),BENCH_DATA_IMAGE=str(root/'disk'))
            for key in ['RSS_QEMU_DATA_DIR','RSS_LINUX_BIOS','BENCH_RESULTS_IMAGE']:env.pop(key,None)
            old=subprocess.run(['bash',str(script),'64','128'],env=env,capture_output=True,text=True,check=True)
            args=json.loads(old.stdout);self.assertNotIn('-bios',args);self.assertNotIn('-L',args)
            env.update(RSS_QEMU_DATA_DIR=str(data),RSS_LINUX_BIOS=str(bios))
            new=subprocess.run(['bash',str(script),'64','128'],env=env,capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(new.stdout),['-L',str(data),'-bios',str(bios),*args])


if __name__=='__main__':unittest.main()
