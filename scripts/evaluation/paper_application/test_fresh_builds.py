"""Native product admission must distinguish ordinary and matched counter builds."""
import unittest

import application_protocol as rules
from qualify_fresh_application_inputs import expected_build_commands, validate_native_build


def fixture(system, enabled=False, baseline=False, vpa=False):
    feature = 'breakdown_counters' if enabled else 'single_vmar_alloc' if baseline else ''
    bench = 'artifact_busy_poll' if baseline or vpa else 'artifact_busy_poll,lazy_tlb_flush_on_unmap'
    commands = [
        ['make', '-C', '/work/source', '/work/source/target/osdk-tool/bin/cargo-osdk'],
        ['make', '-C', '/work/source', 'kernel_benchmark', 'RELEASE_LTO=1',
         'FEATURES=' + feature, 'BENCH_FEATURES=' + bench, 'SMP=1', 'MEM=64G',
         'ARTIFACT_INITRAMFS=/inputs/artifact-initramfs.cpio.gz'],
    ]
    features = {}
    for name in ('ostd', 'aster-core', 'asterinas'):
        values = ['default', 'cvm_guest'] if name == 'ostd' else ['cvm_guest', 'artifact_busy_poll']
        if not baseline and not vpa:
            values.append('lazy_tlb_flush_on_unmap')
        if enabled:
            values.append('breakdown_counters')
        if baseline and name != 'ostd':
            values.append('single_vmar_alloc')
        features[name] = values
    native = dict(kind='fresh_fixed_source_build', status='built', system=system,
        source_commit='unit-source', source_path='/work/source', git_context=None,
        source_before_direct_comparison=True, source_after_direct_comparison=True,
        commands=[dict(argv=argv, cwd='/work/source', exit_code=0) for argv in commands],
        environment=dict(CARGO_NET_OFFLINE='true', RUSTUP_TOOLCHAIN='nightly-2026-07-21',
            CARGO_HOME='/work/cargo-home', **{key: None for key in ('RUSTFLAGS',
            'CARGO_ENCODED_RUSTFLAGS', 'CARGO_TARGET_DIR', 'MAKEFLAGS', 'MAKEOVERRIDES',
            'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'BASH_ENV')}), features=features)
    outer = dict(kind='finite_native_build', status='built', native_exit_code=0,
        actual_image=rules.IMAGE, actual_create_inspect=dict(Image=rules.IMAGE),
        actual_final_inspect=dict(Image=rules.IMAGE, State=dict(Running=False, Pid=0)))
    preparation = dict(source_commit='unit-source', canonical_source_path='/work/source', guests=0)
    return native, outer, preparation


class FreshBuilds(unittest.TestCase):
    def admit(self, values, system):
        return validate_native_build(*values, system, 'unit-source')

    def test_all_ordinary_states_keep_their_actual_native_commands(self):
        for system, options in [('corten-adv', {}), ('corten-rw', {}),
                ('corten-adv-vpa', dict(vpa=True)), ('corten-base', dict(baseline=True))]:
            with self.subTest(system=system):
                values = fixture(system, **options)
                self.assertEqual(expected_build_commands(system), [r['argv'] for r in values[0]['commands']])
                self.admit(values, system)

    def test_enabled_adv_and_rw_require_matched_collector_features(self):
        for system in ('corten-adv-counter', 'corten-rw-counter'):
            with self.subTest(system=system):
                self.admit(fixture(system, enabled=True), system)

    def test_missing_counter_feature_is_rejected(self):
        values = fixture('corten-adv-counter', enabled=True)
        values[0]['features']['ostd'].remove('breakdown_counters')
        with self.assertRaises(ValueError):
            self.admit(values, 'corten-adv-counter')

    def test_counter_product_cannot_be_labelled_ordinary(self):
        with self.assertRaises(ValueError):
            self.admit(fixture('corten-adv', enabled=True), 'corten-adv')

    def test_historical_canonical_path_and_configuration_kind_are_rejected(self):
        for key, value in [('source_path', '/work/build/source'),
                           ('kind', 'breakdown_retained_build_inputs')]:
            values = fixture('corten-rw-counter', enabled=True)
            values[0][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.admit(values, 'corten-rw-counter')

    def test_wrong_native_command_and_unknown_state_are_rejected(self):
        values = fixture('corten-adv-counter', enabled=True)
        values[0]['commands'][1]['argv'][5] = 'FEATURES='
        with self.assertRaises(ValueError):
            self.admit(values, 'corten-adv-counter')
        with self.assertRaises(ValueError):
            expected_build_commands('corten-invented-counter')


if __name__ == '__main__':
    unittest.main()
