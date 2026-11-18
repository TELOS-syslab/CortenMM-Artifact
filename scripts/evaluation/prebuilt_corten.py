#!/usr/bin/env python3
"""Bind and launch retained ordinary Corten kernels without relabeling their build.

prepare verifies original build receipts/products and an extracted source tree.
describe/launch recheck all bound product/runtime bytes. Default bench.sh builds
remain unchanged; CORTEN_PREBUILT_MANIFEST explicitly selects this mode.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def bind(path, expected=None, role=None):
    path = Path(path).resolve(strict=True)
    actual = sha(path)
    if expected is not None and actual != expected:
        raise ValueError(f'SHA256 mismatch: {path}')
    return dict(path=str(path), sha256=actual, role=role, bytes=path.stat().st_size)


def write(path, data):
    with Path(path).open('x') as stream:
        json.dump(data, stream, indent=2)
        stream.write('\n')


def read(path):
    return json.loads(Path(path).read_text())


def ordinary_features(evidence):
    if evidence.get('lazy') is not True:
        raise ValueError('Ordinary lazy feature evidence is missing')
    fingerprints = evidence['fingerprints']
    for component in ('ostd', 'aster-core', 'asterinas'):
        features = set(fingerprints[component]['features'])
        if 'lazy_tlb_flush_on_unmap' not in features:
            raise ValueError(f'Missing ordinary lazy TLB feature in {component}')
        forbidden = {f for f in features if any(word in f for word in
                     ('breakdown', 'profile', 'memory_accounting', 'latr_count', 'single_vmar'))}
        if forbidden:
            raise ValueError(f'Diagnostic/ablation features in {component}: {sorted(forbidden)}')
    if 'artifact_busy_poll' not in fingerprints['aster-core']['features']:
        raise ValueError('Ordinary artifact_busy_poll feature is missing')
    return {key: value['features'] for key, value in fingerprints.items()}


def prepare_variant(system, receipt_path, commit, source_root):
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Expected accepted source commit must be a full lowercase Git SHA')
    receipt_path = Path(receipt_path).resolve(strict=True)
    directory = receipt_path.parent
    receipt = read(receipt_path)
    if (receipt.get('status'), receipt.get('variant'), receipt.get('arm'), receipt.get('commit')) != (
            'passed', system.removeprefix('corten-'), 'baseline', commit):
        raise ValueError(f'Build receipt is not the requested accepted ordinary baseline: {receipt_path}')
    evidence = []
    for relative in ('command.json', 'generated-locks.json', 'feature-evidence.json', 'kernel-command/result.json'):
        evidence.append(bind(directory / relative, receipt['bindings'][relative], relative))
    evidence.append(bind(directory.parent / 'sdk-manifest.json', receipt['sdk_manifest_sha256'], 'sdk-manifest'))
    source_manifest = directory / 'source-manifest.json'
    evidence.append(bind(source_manifest, receipt['source_manifest_sha256'], 'source-manifest'))
    source = read(source_manifest)
    if source['git_commit'] != commit:
        raise ValueError('Frozen source commit differs from accepted build commit')
    evidence.append(bind(directory / 'source.tar', source['source_sha256'], 'source-archive'))
    source_root = Path(source_root).resolve(strict=True)
    for relative, item in source['entries'].items():
        path = source_root / relative
        if Path(relative).is_absolute() or '..' in Path(relative).parts:
            raise ValueError('Unsafe source manifest path')
        if item['mode'] == '120000':
            if not path.is_symlink() or os.readlink(path) != item['target']:
                raise ValueError(f'Source symlink mismatch: {path}')
        else:
            if path.is_symlink():
                raise ValueError(f'Source unexpectedly became a symlink: {path}')
            bind(path, item['sha256'])
            if bool(path.stat().st_mode & 0o111) != (item['mode'] == '100755'):
                raise ValueError(f'Source executable mode mismatch: {path}')
    locks = read(directory / 'generated-locks.json')
    lock_relative = 'osdk/asterinas-run-base/Cargo.lock'
    if set(locks) != {lock_relative}:
        raise ValueError('Expected exactly the ordinary generated run-base Cargo.lock')
    artifacts = [bind(directory / 'kernel.iso', receipt['bindings']['kernel.iso'], 'iso'),
                 bind(directory / 'kernel.elf', receipt['bindings']['kernel.elf'], 'elf'),
                 bind(directory / 'locks' / lock_relative, locks[lock_relative], 'generated-cargo-lock')]
    return dict(system=system, commit=commit, receipt=bind(receipt_path, role='build-result'),
                source_root=str(source_root), source_manifest_sha256=receipt['source_manifest_sha256'],
                verified_source_entries=len(source['entries']), original_build_source_path=receipt['source_path'],
                features=ordinary_features(read(directory / 'feature-evidence.json')),
                artifacts=artifacts, build_evidence=evidence)


def inspect(manifest_path, system):
    manifest_path = Path(manifest_path).resolve(strict=True)
    manifest = read(manifest_path)
    if manifest.get('schema_version') != 1 or manifest.get('kind') != 'retained_ordinary_corten_builds':
        raise ValueError('Unsupported prebuilt manifest')
    variant = manifest['variants'][system]
    for variable, role in [('ARTIFACT_INITRAMFS', 'initramfs'), ('BENCH_DATA_IMAGE', 'benchmark_disk'),
                           ('ARTIFACT_EXT2_IMAGE', 'ext2'), ('ARTIFACT_EXFAT_IMAGE', 'exfat'), ('QEMU', 'qemu')]:
        if os.environ.get(variable) and Path(os.environ[variable]).resolve() != Path(manifest['runtime_inputs'][role]['path']).resolve():
            raise ValueError(f'{variable} conflicts with the bound prebuilt runtime')
    for item in [variant['receipt'], *variant['artifacts'], *variant['build_evidence'], *manifest['runtime_inputs'].values()]:
        bind(item['path'], item['sha256'])
    receipt = read(variant['receipt']['path'])
    if (receipt.get('commit') != variant['commit'] or receipt.get('status') != 'passed' or receipt.get('arm') != 'baseline'
            or receipt.get('variant') != system.removeprefix('corten-') or variant.get('system') != system):
        raise ValueError('Original receipt no longer describes the selected accepted ordinary build')
    artifacts = {item['role']: item for item in variant['artifacts']}
    evidence = {item['role']: item for item in variant['build_evidence']}
    if set(artifacts) != {'iso', 'elf', 'generated-cargo-lock'} or len(artifacts) != len(variant['artifacts']):
        raise ValueError('Prebuilt product roles differ from the ordinary build')
    for role in ('iso', 'elf'):
        if artifacts[role]['sha256'] != receipt['bindings']['kernel.' + role]:
            raise ValueError('Prebuilt product hash is not bound by the original build receipt')
    for role in ('command.json', 'generated-locks.json', 'feature-evidence.json', 'kernel-command/result.json'):
        if evidence[role]['sha256'] != receipt['bindings'][role]:
            raise ValueError('Sidecar hash differs from original build receipt')
    if (evidence['source-manifest']['sha256'] != receipt['source_manifest_sha256'] or
            variant['source_manifest_sha256'] != receipt['source_manifest_sha256'] or
            evidence['sdk-manifest']['sha256'] != receipt['sdk_manifest_sha256']):
        raise ValueError('Source/SDK identity differs from original build receipt')
    source = read(evidence['source-manifest']['path'])
    if source['git_commit'] != variant['commit'] or source['source_sha256'] != evidence['source-archive']['sha256']:
        raise ValueError('Frozen source archive/commit differs from retained identity')
    locks = read(evidence['generated-locks.json']['path'])
    if locks != {'osdk/asterinas-run-base/Cargo.lock': artifacts['generated-cargo-lock']['sha256']}:
        raise ValueError('Generated Cargo.lock differs from original bound sidecar')
    if ordinary_features(read(next(item['path'] for item in variant['build_evidence'] if item['role'] == 'feature-evidence.json'))) != variant['features']:
        raise ValueError('Frozen features changed')
    return dict(manifest=bind(manifest_path, role='prebuilt-manifest'), variant=variant,
                runtime_inputs=manifest['runtime_inputs'],
                source_identity_policy='Retained build commit and frozen source manifest; current harness/repository identity is separate. No rebuild or new embedded commit is claimed.')


def qemu_argv(description, cpus, memory_gib, port):
    if cpus < 1 or memory_gib < 1 or not 1 <= port <= 65535:
        raise ValueError('Positive CPUs/memory and a valid QMP port are required')
    runtime = {key: value['path'] for key, value in description['runtime_inputs'].items()}
    iso = next(item['path'] for item in description['variant']['artifacts'] if item['role'] == 'iso')
    for path in [iso, runtime['ext2'], runtime['exfat'], runtime['benchmark_disk']]:
        if ',' in path or '\n' in path:
            raise ValueError('QEMU drive paths cannot contain commas/newlines')
    argv = [runtime['qemu'], '-drive', f'file={iso},format=raw,index=2,media=cdrom',
            '-cpu', 'host', '-machine', 'q35,kernel-irqchip=split', '-smp', str(cpus), '-m', f'{memory_gib}G',
            '-no-reboot', '-display', 'none', '-serial', 'stdio', '-monitor', 'none', '-nic', 'none',
            '-qmp', f'tcp:127.0.0.1:{port},server=on,wait=off',
            '-device', 'isa-debug-exit,iobase=0xf4,iosize=0x04']
    for index, key in enumerate(('ext2', 'exfat', 'benchmark_disk')):
        argv += ['-drive', f'if=none,format=raw,id=x{index},file={runtime[key]},snapshot=on']
    for index in range(3):
        argv += ['-device', f'virtio-blk-pci,drive=x{index},disable-legacy=on,disable-modern=off,num-queues=1']
    return argv + ['-bios', runtime['bios'], '-accel', 'kvm']


def launch(description, cpus, memory_gib, port, output):
    argv = qemu_argv(description, cpus, memory_gib, port)
    output = Path(output)
    if output.exists():
        raise FileExistsError(output)
    proc = None
    record = dict(schema_version=1, started_unix=time.time(), qemu_argv=argv, prebuilt=description,
                  status='starting', qemu_exit_code=None, launcher_exit_code=None)
    def interrupt(signum, frame):
        raise KeyboardInterrupt(f'Interrupted by signal {signum}')
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    try:
        proc = subprocess.Popen(argv)
        actual = proc.wait()
        # OSDK maps the isa-debug-exit success status. Preserve the original status.
        code = 0 if actual == 33 else actual
        record.update(status='exited', qemu_exit_code=actual, launcher_exit_code=code)
        return code
    except BaseException as exc:
        record.update(status='interrupted', error=f'{type(exc).__name__}: {exc}')
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        record.update(qemu_exit_code=proc.returncode if proc else None, launcher_exit_code=130)
        raise
    finally:
        record['ended_unix'] = time.time()
        write(output, record)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest='action', required=True)
    prepare = sub.add_parser('prepare')
    for variant in ('adv', 'rw'):
        prepare.add_argument(f'--{variant}-build-result', type=Path)
        prepare.add_argument(f'--{variant}-commit')
        prepare.add_argument(f'--{variant}-source-root', type=Path)
    prepare.add_argument('--initramfs', type=Path, required=True)
    prepare.add_argument('--benchmark-disk', type=Path, required=True)
    prepare.add_argument('--ext2-image', type=Path, required=True)
    prepare.add_argument('--exfat-image', type=Path, required=True)
    prepare.add_argument('--qemu', type=Path, default=Path('/usr/local/qemu/bin/qemu-system-x86_64'))
    prepare.add_argument('--bios', type=Path, default=Path('/root/ovmf/release/OVMF.fd'))
    prepare.add_argument('--output', type=Path, required=True)
    for action in ('describe', 'launch'):
        parser = sub.add_parser(action)
        parser.add_argument('--manifest', type=Path, required=True)
        parser.add_argument('--system', choices=['corten-adv', 'corten-rw'], required=True)
        parser.add_argument('--output', type=Path, required=True)
        if action == 'launch':
            parser.add_argument('--cpus', type=int, required=True)
            parser.add_argument('--memory-gib', type=int, required=True)
            parser.add_argument('--qmp-port', type=int, required=True)
    args = ap.parse_args()
    try:
        if args.action == 'prepare':
            variants = {}
            for variant in ('adv', 'rw'):
                receipt, commit, source = (getattr(args, variant + suffix) for suffix in ('_build_result', '_commit', '_source_root'))
                if any(value is not None for value in (receipt, commit, source)):
                    if not all(value is not None for value in (receipt, commit, source)):
                        raise ValueError(f'{variant}: receipt, expected commit and extracted source root must be supplied together')
                    variants['corten-' + variant] = prepare_variant('corten-' + variant, receipt, commit, source)
            if not variants:
                raise ValueError('Supply at least one accepted variant')
            runtime = {key: bind(path, role=key) for key, path in dict(initramfs=args.initramfs,
                       benchmark_disk=args.benchmark_disk, ext2=args.ext2_image, exfat=args.exfat_image,
                       qemu=args.qemu, bios=args.bios).items()}
            write(args.output, dict(schema_version=1, kind='retained_ordinary_corten_builds', variants=variants,
                                   runtime_inputs=runtime, prepared_unix=time.time(),
                                   note='Original source/build/input identities retained. External initramfs is context; actual Corten boot archive is embedded in the bound ISO.'))
            return 0
        description = inspect(args.manifest, args.system)
        if args.action == 'describe':
            write(args.output, description)
            return 0
        return launch(description, args.cpus, args.memory_gib, args.qmp_port, args.output)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f'prebuilt_corten: {exc}', file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
