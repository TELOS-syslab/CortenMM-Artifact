"""Qualify actual newly built fixed-source products, without historical labels."""
import argparse
import filecmp
import json
from pathlib import Path
import shutil
import time
import application_inputs
import application_protocol as rules
import rss_execution_context as context
from qualify_application_inputs import active, compare_iso, compare_source, save


def expected_build_commands(system):
    counter = system in ('corten-adv-counter', 'corten-rw-counter')
    ordinary = system.removesuffix('-counter') if counter else system
    rules.require(ordinary in rules.SYSTEMS and ordinary != 'linux', 'Unknown native build state')
    feature = 'breakdown_counters' if counter else 'single_vmar_alloc' if ordinary == 'corten-base' else ''
    benchmark = ('artifact_busy_poll,lazy_tlb_flush_on_unmap'
                 if ordinary in ('corten-adv', 'corten-rw') else 'artifact_busy_poll')
    return [
        ['make', '-C', '/work/source', '/work/source/target/osdk-tool/bin/cargo-osdk'],
        ['make', '-C', '/work/source', 'kernel_benchmark', 'RELEASE_LTO=1',
         'FEATURES=' + feature, 'BENCH_FEATURES=' + benchmark, 'SMP=1', 'MEM=64G',
         'ARTIFACT_INITRAMFS=/inputs/artifact-initramfs.cpio.gz'],
    ]


def validate_native_build(native, outer, configuration, system, expected_source):
    rules.require(native['kind'] == 'fresh_fixed_source_build' and native['status'] == 'built'
                  and native['system'] == system and native['source_commit'] == expected_source,
                  'Require an actual successful build of the declared fixed source')
    rules.require(outer['kind'] == 'finite_native_build' and outer['status'] == 'built'
                  and outer['native_exit_code'] == 0 and outer['actual_image'] == rules.IMAGE,
                  'Actual native build/image did not pass')
    rules.require(outer['actual_create_inspect']['Image'] == rules.IMAGE
                  and outer['actual_final_inspect']['Image'] == rules.IMAGE
                  and outer['actual_final_inspect']['State']['Running'] is False
                  and outer['actual_final_inspect']['State']['Pid'] == 0,
                  'Build runtime identity or clean completion differs')
    rules.require(native['source_path'] == '/work/source' and native['git_context'] is None
                  and native['source_before_direct_comparison'] is True
                  and native['source_after_direct_comparison'] is True,
                  'Actual canonical source checks are incomplete')
    commands = [row for row in native['commands'] if row['argv'][0] == 'make']
    rules.require([row['argv'] for row in commands] == expected_build_commands(system)
                  and all(row['cwd'] == '/work/source' and row['exit_code'] == 0 for row in native['commands']),
                  'Actual native build commands or successful completion differ')
    rules.require(configuration['source_commit'] == expected_source
                  and configuration['canonical_source_path'] == '/work/source'
                  and configuration['guests'] == 0, 'Native build preparation differs')
    environment = native['environment']
    rules.require(environment['CARGO_NET_OFFLINE'] == 'true'
                  and environment['RUSTUP_TOOLCHAIN'] == 'nightly-2026-07-21'
                  and environment['CARGO_HOME'] == '/work/cargo-home', 'Actual compiler environment differs')
    overrides = ('RUSTFLAGS', 'CARGO_ENCODED_RUSTFLAGS', 'CARGO_TARGET_DIR', 'MAKEFLAGS',
                 'MAKEOVERRIDES', 'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'BASH_ENV')
    rules.require(all(environment[name] is None for name in overrides), 'Undeclared build override')
    features = native['features']
    counter = system in ('corten-adv-counter', 'corten-rw-counter')
    ordinary = system.removesuffix('-counter') if counter else system
    rules.require(set(features) == {'ostd', 'aster-core', 'asterinas'}, 'Missing native resolved features')
    for component, actual in features.items():
        expected = {'default', 'cvm_guest'} if component == 'ostd' else {'cvm_guest', 'artifact_busy_poll'}
        if ordinary in ('corten-adv', 'corten-rw'):
            expected.add('lazy_tlb_flush_on_unmap')
        if counter:
            expected.add('breakdown_counters')
        if ordinary == 'corten-base' and component != 'ostd':
            expected.add('single_vmar_alloc')
        rules.require(set(actual) == expected, 'Nonordinary or wrong ablation features')
    return native


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    plan = rules.read(args.plan)
    rules.require(plan['kind'] == 'fresh_fixed_application_input_plan', 'Require an explicit fresh-product plan')
    active(plan)
    args.output.mkdir(exist_ok=False)
    common = Path(plan['common_payload'])
    source_configuration = rules.read(plan['source_configuration'])
    systems = plan['systems']
    rules.require(set(systems) == set(rules.SYSTEMS) - {'linux'}, 'Require all four native states')
    common_sdk = Path(systems['corten-adv']['work_alias']) / 'source/target/osdk-tool/bin/cargo-osdk'
    selections = {}
    for system, row in systems.items():
        active(plan)
        work = Path(row['work_alias'])
        variant = 'rw' if system == 'corten-rw' else 'adv'
        expected = source_configuration[variant]
        source_archive = Path(plan['accepted_archives'][variant])
        rules.require(source_archive.name == expected['archive']
                      and source_archive.stat().st_size == expected['bytes'], 'Actual accepted archive selection differs')
        native_path = work / 'build/configuration.json'
        outer_path = work / 'outer-build/configuration.json'
        native = validate_native_build(rules.read(native_path), rules.read(outer_path),
                                       rules.read(work / 'configuration.json'), system, expected['commit'])
        compare_source(work / 'source', source_archive)
        rules.require(native['source_files'] == expected['files'], 'Actual native source membership differs')
        sdk = work / 'source/target/osdk-tool/bin/cargo-osdk'
        rules.require(filecmp.cmp(sdk, common_sdk, shallow=False), 'Fresh canonical SDKs differ')
        products = {}
        for role, filename, original in [('iso', 'kernel.iso', 'asterinas-osdk-bin.iso'),
                                         ('elf', 'kernel.elf', 'asterinas-osdk-bin.elf')]:
            path = work / 'products' / filename
            rules.require(native['products'][role]['path'] == '/work/products/' + filename
                          and native['products'][role]['bytes'] == path.stat().st_size
                          and filecmp.cmp(path, work / 'source/target/osdk' / original, shallow=False),
                          'Actual products differ from successful native outputs')
            products[role] = rules.item(path)
        output = args.output / system
        output.mkdir()
        iso_reads = [compare_iso(products['iso']['path'], '/boot/asterinas-osdk-bin',
                                 products['elf']['path'], output / 'iso-elf.log'),
                     compare_iso(products['iso']['path'], '/boot/initramfs.cpio.gz',
                                 common, output / 'iso-payload.log')]
        configuration = dict(kind='application_fresh_fixed_build', system=system,
            accepted_source_commit=expected['commit'], source_configuration=rules.item(plan['source_configuration']),
            accepted_source_archive=rules.item(source_archive), native_build_configuration=rules.item(native_path),
            outer_build_configuration=rules.item(outer_path), build_preparation=rules.item(work / 'configuration.json'),
            image_id=rules.IMAGE, canonical_source_path='/work/source', selected_products=products,
            payload=rules.item(common), compiler_version=native['rustc'].splitlines()[0],
            features=native['features'], commands=expected_build_commands(system),
            source_direct_byte_mode_link_comparison=True, iso_payload_direct_byte_comparison=True,
            iso_kernel_direct_byte_comparison=True, sdk_common_direct_byte_comparison=True,
            products_equal_actual_native_build_outputs=True, iso_read_commands=iso_reads,
            qualified_unix_ns=time.time_ns(), remote_readiness=False, measurements=0)
        save(output / 'configuration.json', configuration)
        selections[system] = dict(products=products, payload=rules.item(common),
                                  receipt=rules.item(output / 'configuration.json'))
    save(args.output / 'selections.json', selections)
    source = Path(systems['corten-adv']['work_alias']) / 'source'
    save(args.output / 'guest-inputs.json', application_inputs.prepare(common, source))
    qemu = Path(shutil.which('qemu-system-x86_64')).resolve(strict=True)
    data = qemu.parents[1] / 'share/qemu'
    bios = data / 'bios-256k.bin'
    rules.require(bios.is_file(), 'Missing native Linux firmware')
    save(Path('/operations/qemu-data.json'), context.inventory(data))
    roles = dict(qemu=rules.item(qemu), initramfs=rules.item(common), bios_linux=rules.item(bios),
                 bios_corten=rules.item('/root/ovmf/release/OVMF.fd'),
                 ext2=rules.item('/inputs/common/ext2.img'), exfat=rules.item('/inputs/common/exfat.img'),
                 benchmark_disk=rules.item('/inputs/common/benchmark-disk.img'))
    save(Path('/operations/runtime-inputs.json'), dict(kind='actual_readonly_image_and_common_inputs',
         runtime_inputs=roles, bios=rules.item(bios), firmware_inventory=rules.item('/operations/qemu-data.json'),
         image_id=rules.IMAGE, qemu_data_dir=str(data), no_new_build_during_guest=True))
    linux = Path('/inputs/common/bzImage')
    original_linux = Path('/root/linux-6.13.8/bzImage')
    rules.require(filecmp.cmp(linux, original_linux, shallow=False),
                  'Retained original performance Linux differs from immutable image')
    save(Path('/operations/linux-selection.json'), dict(kind='retained_original_performance_linux',
         kernel=rules.item(linux), original_image=rules.IMAGE, original_image_path=str(original_linux),
         direct_cold_byte_comparison=True, memory_diagnostic_kernel=False,
         original_config=None, original_symbols=None))
    print('All four actual fixed-source products qualified directly; zero VMs/performance observations')


if __name__ == '__main__':
    main()
