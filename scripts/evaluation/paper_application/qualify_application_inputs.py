"""Compare actual retained canonical source/SDK/ELF/ISO/payload before admission."""
import argparse
import filecmp
import io
import json
import os
from pathlib import Path
import stat
import shutil
import subprocess
import tarfile
import time
import urllib.request
import application_inputs
import application_protocol as rules


def active(plan):
    admission = plan['admission']
    with urllib.request.urlopen(admission['lock_url'], timeout=20) as response:
        leases = json.load(response)['machines']['avalon']['leases']
    assert any(x['id'] == admission['lease'] and x['state'] == 'active'
               and x['mode'] == 'exclusive' and x['priority'] == 50 for x in leases)
    assert not any(x['state'] == 'waiting' and x['priority'] > 50 for x in leases)
    assert Path(admission['boot_id_path']).read_text().strip() == admission['physical_boot']


def save(path, value):
    with Path(path).open('x') as stream:
        json.dump(value, stream, indent=2)
        stream.write('\n')


def compare_source(source, archive):
    actual = {}
    for parent, directories, files in os.walk(source, followlinks=False):
        if Path(parent) == source:
            assert '.git' not in directories, 'Retained canonical source must remain its actual Git-free export'
            directories[:] = [name for name in directories if name != 'target']
        for name in list(directories):
            path = Path(parent) / name
            if path.is_symlink():
                actual[str(path.relative_to(source))] = path
                directories.remove(name)
        for name in files:
            path = Path(parent) / name
            actual[str(path.relative_to(source))] = path
    with tarfile.open(archive) as expected:
        members = {member.name: member for member in expected if not member.isdir()}
        assert set(actual) == set(members), 'Retained actual source membership differs from accepted archive'
        for name, member in members.items():
            path = actual[name]
            if member.issym():
                assert path.is_symlink() and os.readlink(path) == member.linkname
            else:
                assert member.isfile() and not path.is_symlink()
                assert path.stat().st_mode & 0o111 == member.mode & 0o111
                assert path.read_bytes() == expected.extractfile(member).read(), name


def compare_iso(iso, member, reference, log):
    argv = ['xorriso', '-osirrox', 'on', '-indev', str(iso), '-concat', 'overwrite', '-', member]
    with Path(log).open('xb') as errors:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=errors)
        try:
            with Path(reference).open('rb') as expected:
                while True:
                    block = proc.stdout.read(1024 * 1024)
                    assert expected.read(len(block) if block else 1) == block, 'Actual boot ISO bytes differ: ' + member
                    if not block:
                        break
            assert proc.wait(timeout=60) == 0, 'Native ISO read failed'
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    return argv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    plan = rules.read(args.plan)
    active(plan)
    args.output.mkdir(exist_ok=False)
    common = Path(plan['common_payload'])
    sdk = Path(plan['common_sdk'])
    selected = {}
    for system, row in plan['systems'].items():
        active(plan)
        work = Path(row['work_alias'])
        original = rules.read(work / 'build-receipts/build.json')
        assert original['status'] == 'built' and original['source_path'] == '/work/source'
        invocation = rules.read(row['original_invocation_alias'])
        assert invocation['status'] == 'passed'
        saved_system = invocation['systems'][row['original_system']]
        original_image = saved_system.get('actual_image_id', invocation.get('actual_image_id'))
        assert isinstance(original_image, str) and original_image.removeprefix('sha256:') == rules.IMAGE
        assert saved_system['binding']['receipt']['path'] == row['original_native_build_path']
        variant = 'rw' if system == 'corten-rw' else 'adv'
        assert original['accepted_commit'] == plan['accepted_refs'][variant]
        source_archive = Path(plan['accepted_archives'][variant])
        compare_source(work / 'source', source_archive)
        assert filecmp.cmp(work / 'input/initramfs.cpio.gz', common, shallow=False)
        assert filecmp.cmp(work / 'source/target/osdk-tool/bin/cargo-osdk', sdk, shallow=False)
        feature = 'single_vmar_alloc' if system == 'corten-base' else ''
        benchmark = 'artifact_busy_poll,lazy_tlb_flush_on_unmap' if system in ('corten-adv', 'corten-rw') else 'artifact_busy_poll'
        commands = [['make', '-C', '/work/source', '/work/source/target/osdk-tool/bin/cargo-osdk'],
                    ['make', '-C', '/work/source', 'kernel_benchmark', 'RELEASE_LTO=1', 'FEATURES=' + feature,
                     'BENCH_FEATURES=' + benchmark, 'SMP=1', 'MEM=64G', 'ARTIFACT_INITRAMFS=/work/input/initramfs.cpio.gz']]
        assert [x['argv'] for x in original['commands']] == commands
        assert [x['returncode'] for x in original['commands']] == [0, 0]
        assert original['build_Git_context'] is None
        assert original['SDK']['path'] == '/work/source/target/osdk-tool/bin/cargo-osdk' and original['SDK']['source_path'] == '/work/source'
        assert all(x['cwd'] == '/work/source' for x in original['commands'])
        environment = original['environment']
        assert environment['RUSTUP_TOOLCHAIN'] == 'nightly-2026-07-21' and environment['CARGO_NET_OFFLINE'] == 'true'
        overrides = ('RUSTFLAGS', 'CARGO_ENCODED_RUSTFLAGS', 'CARGO_TARGET_DIR', 'MAKEFLAGS', 'MAKEOVERRIDES',
                     'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'BASH_ENV')
        ordinary = system in ('corten-adv', 'corten-rw')
        driver = Path('/inputs/expected-builders') / ('ordinary-native-build.txt' if ordinary else 'ablation-native-build.txt')
        assert filecmp.cmp(work / 'build.py', driver, shallow=False), 'Actual retained driver source differs from reviewed native source'
        assert environment['RUSTFLAGS'] is None and environment['CARGO_ENCODED_RUSTFLAGS'] is None
        assert all(environment[name] is None for name in overrides if name in environment)
        if not ordinary:
            assert all(name in environment for name in overrides)
        for component in ('ostd', 'aster_core', 'asterinas'):
            features = set(original['features'][component])
            if system in ('corten-adv', 'corten-rw'):
                assert 'lazy_tlb_flush_on_unmap' in features
                assert not any(any(word in name for word in ('memory_accounting', 'breakdown', 'profile', 'latr_count', 'single_vmar')) for name in features)
            else:
                expected = {'default', 'cvm_guest'} if component == 'ostd' else {'cvm_guest', 'artifact_busy_poll'}
                if feature and component != 'ostd':
                    expected.add(feature)
                assert features == expected
        assert 'artifact_busy_poll' in original['features']['aster_core']
        products = {}
        for role, name, native_name in [('iso', 'kernel.iso', 'asterinas-osdk-bin.iso'), ('elf', 'kernel.elf', 'asterinas-osdk-bin.elf')]:
            actual = Path(row['product_alias']) / name
            assert filecmp.cmp(actual, work / 'products' / name, shallow=False)
            assert filecmp.cmp(actual, work / 'source/target/osdk' / native_name, shallow=False)
            products[role] = rules.item(actual)
        directory = args.output / system
        directory.mkdir()
        reads = [compare_iso(products['iso']['path'], '/boot/asterinas-osdk-bin', products['elf']['path'], directory / 'iso-kernel-read.log'),
                 compare_iso(products['iso']['path'], '/boot/initramfs.cpio.gz', common, directory / 'iso-payload-read.log')]
        config = dict(kind='application_retained_canonical_build', system=system, retained_build_reused=True, new_build_claim=False,
                      original_native_status=original['status'], retained_build_directory=row['original_host_directory'],
                      image_id=original_image.removeprefix('sha256:'), canonical_source_path='/work/source', accepted_source_commit=plan['accepted_refs'][variant],
                      original_native_build_path=row['original_native_build_path'], original_invocation_path=row['original_invocation_path'],
                      accepted_source_archive=rules.item(source_archive), selected_products=products, payload=rules.item(common),
                      compiler_version=original['rustc'].splitlines()[0], features=original['features'], commands=commands, original_command_exit_codes=[0, 0],
                      compiler_environment={name: environment[name] for name in (*overrides, 'RUSTUP_TOOLCHAIN', 'CARGO_NET_OFFLINE') if name in environment},
                      unrecorded_environment_keys=[name for name in overrides if name not in environment],
                      original_native_build_driver_direct_byte_comparison=True,
                      original_build_started_unix_ns=original['started_unix_ns'], original_build_ended_unix_ns=original['ended_unix_ns'],
                      source_direct_byte_mode_link_comparison=True, common_payload_direct_byte_comparison=True,
                      iso_payload_direct_byte_comparison=True, iso_kernel_direct_byte_comparison=True,
                      sdk_common_direct_byte_comparison=True, products_equal_actual_native_build_outputs=True,
                      iso_read_commands=reads, qualified_unix=time.time(), remote_readiness=False, measurements=0)
        save(directory / 'configuration.json', config)
        selected[system] = dict(products=products, payload=rules.item(common), receipt=rules.item(directory / 'configuration.json'))
    assert set(selected) == set(rules.SYSTEMS) - {'linux'}
    source = Path(plan['systems']['corten-adv']['work_alias']) / 'source'
    save(args.output / 'guest-inputs.json', application_inputs.prepare(common, source))
    save(args.output / 'selections.json', selected)
    import rss_execution_context as context
    qemu = Path(shutil.which('qemu-system-x86_64')).resolve(strict=True)
    data = qemu.parents[1] / 'share/qemu'
    bios = data / 'bios-256k.bin'
    assert bios.is_file()
    save(Path('/operations/qemu-data.json'), context.inventory(data))
    roles = dict(qemu=rules.item(qemu), initramfs=rules.item(common),
                 bios_linux=rules.item(bios),bios_corten=rules.item('/root/ovmf/release/OVMF.fd'),
                 ext2=rules.item('/inputs/common/ext2.img'), exfat=rules.item('/inputs/common/exfat.img'),
                 benchmark_disk=rules.item('/inputs/common/benchmark-disk.img'))
    save(Path('/operations/runtime-inputs.json'), dict(kind='actual_readonly_image_and_common_inputs', runtime_inputs=roles,
         bios=rules.item(bios), firmware_inventory=rules.item('/operations/qemu-data.json'),
         image_id=rules.IMAGE, qemu_data_dir=str(data), no_new_build=True))
    print('Actual4coldcanonical source/SDK/native ELF/ISO/common payload/script byte comparisons passed; no VM or new build')


if __name__ == '__main__':
    main()
