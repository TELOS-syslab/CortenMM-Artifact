"""Exercise ordinary staging on Python without lib2to3; no native build/VM."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class OrdinaryRadixStageTests(unittest.TestCase):
    def test_default_stager_uses_exact_retained_conversion_and_preserves_source(self):
        here=Path(__file__).resolve().parent
        artifact=here.parents[2]
        original=(artifact/'baselines/radixvm/tools/syscalls.py').read_bytes()
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);source=root/'baselines/radixvm';(source/'tools').mkdir(parents=True)
            (source/'tools/syscalls.py').write_bytes(original)
            (source/'param.h').write_text('#define NCPU 128 // HW_qemu maximum number of CPUs\n')
            (source/'Makefile').write_text('fixture:\n\tmv $@.tmp $@\n')
            subprocess.run(['git','init','-q',str(root)],check=True)
            helpers=root/'scripts/evaluation/baselines';helpers.mkdir(parents=True)
            for name in ('stage.py','radixvm_syscalls_python3.py'):shutil.copyfile(here/name,helpers/name)
            subprocess.run(['git','-C',str(root),'add','baselines/radixvm','scripts/evaluation/baselines'],check=True)
            subprocess.run(['git','-C',str(root),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Synthetic staging control'],check=True)
            output=root/'.campaigns/native384'
            result=subprocess.run([sys.executable,'-B',str(helpers/'stage.py'),'radixvm',str(output),'--max-cpus','384'],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual((output/'tools/syscalls.py').read_bytes(),
                             (helpers/'radixvm_syscalls_python3.py').read_bytes())
            self.assertIn('NCPU 384',(output/'param.h').read_text())
            self.assertEqual((source/'tools/syscalls.py').read_bytes(),original)
            self.assertFalse((output/'o.qemu').exists())


if __name__=='__main__':unittest.main()
