"""Small bound-build fixtures exercise prebuilt gates; no real QEMU or VM."""
import json
import os
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest

import prebuilt_corten as prebuilt


class PrebuiltCortenTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.build = self.root / 'adv/baseline'
        self.build.mkdir(parents=True)
        self.source = self.root / 'source'
        self.source.mkdir()
        (self.source / 'file.rs').write_text('original accepted source')
        self.commit = '6' * 40
        self.put('source.tar', b'frozen archive fixture')
        self.put('source-manifest.json', dict(git_commit=self.commit, source_sha256=prebuilt.sha(self.build / 'source.tar'),
            entries={'file.rs': dict(mode='100644', sha256=prebuilt.sha(self.source / 'file.rs'))}))
        self.put('kernel.iso', b'iso')
        self.put('kernel.elf', b'elf')
        self.put('command.json', dict(argv=['make', 'kernel_benchmark', 'RELEASE_LTO=1']))
        self.put('locks/osdk/asterinas-run-base/Cargo.lock', b'generated lock')
        self.put('generated-locks.json', {'osdk/asterinas-run-base/Cargo.lock': prebuilt.sha(self.build / 'locks/osdk/asterinas-run-base/Cargo.lock')})
        self.put('kernel-command/result.json', dict(status='passed'))
        self.put('feature-evidence.json', dict(lazy=True, fingerprints={
            name: dict(features=['lazy_tlb_flush_on_unmap', 'artifact_busy_poll']) for name in ['ostd', 'aster-core', 'asterinas']}))
        (self.build.parent / 'sdk-manifest.json').write_text('{}')
        self.receipt = self.build / 'build-result.json'
        self.put('build-result.json', dict(status='passed', arm='baseline', variant='adv', commit=self.commit,
            source_path='/historical/build/root', source_manifest_sha256=prebuilt.sha(self.build / 'source-manifest.json'),
            sdk_manifest_sha256=prebuilt.sha(self.build.parent / 'sdk-manifest.json'),
            bindings={p: prebuilt.sha(self.build / p) for p in ['kernel.iso', 'kernel.elf', 'command.json', 'generated-locks.json', 'feature-evidence.json', 'kernel-command/result.json']}))

    def put(self, name, value):
        path = self.build / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value if isinstance(value, bytes) else (json.dumps(value) + '\n').encode())

    def variant(self):
        return prebuilt.prepare_variant('corten-adv', self.receipt, self.commit, self.source)

    def manifest(self):
        variant = self.variant()
        runtime = {}
        for name in ['initramfs', 'benchmark_disk', 'ext2', 'exfat', 'qemu', 'bios']:
            path = self.root / name
            path.write_text(name)
            runtime[name] = prebuilt.bind(path, role=name)
        value = dict(schema_version=1, kind='retained_ordinary_corten_builds', variants={'corten-adv': variant}, runtime_inputs=runtime)
        path = self.root / 'manifest.json'
        path.write_text(json.dumps(value))
        return path

    def test_original_source_commit_products_and_features_are_retained(self):
        description = prebuilt.inspect(self.manifest(), 'corten-adv')
        self.assertEqual(description['variant']['commit'], self.commit)
        self.assertEqual(description['variant']['original_build_source_path'], '/historical/build/root')
        self.assertEqual(description['variant']['verified_source_entries'], 1)
        args = prebuilt.qemu_argv(description, 8, 64, 13336)
        self.assertEqual(args[args.index('-smp') + 1], '8')
        self.assertEqual(args[args.index('-m') + 1], '64G')
        self.assertEqual(args[args.index('-cpu') + 1], 'host')
        self.assertEqual(sum('snapshot=on' in arg for arg in args), 3)

    def test_changed_product_fails_before_launch(self):
        manifest = self.manifest()
        self.put('kernel.iso', b'changed image')
        with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
            prebuilt.inspect(manifest, 'corten-adv')

    def test_wrong_variant_commit_or_source_is_rejected(self):
        with self.assertRaises(ValueError):
            prebuilt.prepare_variant('corten-rw', self.receipt, self.commit, self.source)
        with self.assertRaises(ValueError):
            prebuilt.prepare_variant('corten-adv', self.receipt, '7' * 40, self.source)
        (self.source / 'file.rs').write_text('changed source')
        with self.assertRaisesRegex(ValueError, 'SHA256 mismatch'):
            self.variant()

    def test_diagnostic_or_nonlazy_feature_rejected(self):
        for feature in ['breakdown_counters', 'memory_accounting', 'latr_count', 'single_vmar_alloc']:
            evidence = dict(lazy=True, fingerprints={name: dict(features=['lazy_tlb_flush_on_unmap', 'artifact_busy_poll', feature]) for name in ['ostd', 'aster-core', 'asterinas']})
            with self.assertRaisesRegex(ValueError, 'Diagnostic/ablation'):
                prebuilt.ordinary_features(evidence)

    def test_self_consistent_manifest_cannot_replace_receipt_bound_product(self):
        manifest = self.manifest()
        data = prebuilt.read(manifest)
        replacement = self.root / 'other.iso'
        replacement.write_text('replacement')
        for index, item in enumerate(data['variants']['corten-adv']['artifacts']):
            if item['role'] == 'iso':
                data['variants']['corten-adv']['artifacts'][index] = prebuilt.bind(replacement, role='iso')
        manifest.write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, 'not bound by the original build receipt'):
            prebuilt.inspect(manifest, 'corten-adv')

    def test_bench_opt_in_records_original_identity_and_default_still_builds(self):
        manifest = self.manifest()
        harness = self.root / 'harness'
        scripts = harness / 'scripts'
        step = scripts / 'step_by_step_scripts'
        evaluation = scripts / 'evaluation'
        step.mkdir(parents=True)
        evaluation.mkdir()
        source_scripts = Path(__file__).resolve().parents[1]
        shutil.copyfile(source_scripts / 'step_by_step_scripts/bench.sh', step / 'bench.sh')
        shutil.copyfile(source_scripts / 'evaluation/prebuilt_corten.py', evaluation / 'prebuilt_corten.py')
        (evaluation / 'run_vm.py').write_text(
            'import json,pathlib,sys\n'
            'args=sys.argv[1:]\n'
            'out=pathlib.Path(args[args.index("--output")+1])\n'
            '(out/"captured.json").write_text(json.dumps(args))\n')
        for prebuilt_mode in [False, True]:
            output = self.root / ('prebuilt-run' if prebuilt_mode else 'default-run')
            env = dict(os.environ, NR_CPUS='1', BENCH_MEM_GB='64', BENCH_RUN_DIR=str(output),
                       CORTEN_RESULTS_DIR=str(self.root / 'results'), ARTIFACT_INITRAMFS=str(self.root / 'initramfs'))
            for name in ['CORTEN_PREBUILT_MANIFEST', 'CORTEN_RUN_ARGS', 'BENCH_RESULTS_IMAGE', 'QEMU',
                         'ARTIFACT_EXT2_IMAGE', 'ARTIFACT_EXFAT_IMAGE', 'BENCH_DATA_IMAGE']:
                env.pop(name, None)
            if prebuilt_mode:
                env['CORTEN_PREBUILT_MANIFEST'] = str(manifest)
            proc = subprocess.run(['bash', str(step / 'bench.sh'), 'corten-adv', 'test.log', 'true'],
                                  env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            captured = json.loads((output / 'captured.json').read_text())
            command = captured[captured.index('--')+1:]
            if prebuilt_mode:
                self.assertIn('launch', command)
                self.assertEqual(captured[captured.index('--cwd')+1], str(self.source))
                description = json.loads((output / 'prebuilt-source.json').read_text())
                self.assertEqual(description['variant']['commit'], self.commit)
                self.assertIn(str(self.build / 'kernel.iso'), captured)
            else:
                self.assertEqual(command[:2], ['make', 'run_benchmark'])
                self.assertFalse((output / 'prebuilt-source.json').exists())

    def test_qemu_status_mapping_is_exact_and_original_status_saved(self):
        for actual in [33, 17, 0]:
            manifest = self.manifest()
            data = prebuilt.read(manifest)
            qemu = self.root / f'fake-qemu-{actual}'
            qemu.write_text(f'#!/bin/sh\nexit {actual}\n')
            qemu.chmod(0o755)
            data['runtime_inputs']['qemu'] = prebuilt.bind(qemu, role='qemu')
            manifest.write_text(json.dumps(data))
            description = prebuilt.inspect(manifest, 'corten-adv')
            output = self.root / f'launch-{actual}.json'
            mapped = prebuilt.launch(description, 1, 64, 13336, output)
            self.assertEqual(mapped, 0 if actual == 33 else actual)
            self.assertEqual(prebuilt.read(output)['qemu_exit_code'], actual)
            manifest.unlink()


if __name__ == '__main__':
    unittest.main()
