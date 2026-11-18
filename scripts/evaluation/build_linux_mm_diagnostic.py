#!/usr/bin/env python3
"""Build a separate pinned Linux MM diagnostic image; preserve every attempt."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import time

SOURCE_SHA = '259afa59d73d676bec2ae89beacd949e08d54d3f70a7f8b0a742315095751abb'


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def config_values(text):
    values = dict(re.findall(r'^(CONFIG_\w+)=(.*)$', text, re.M))
    values.update({key: 'n' for key in re.findall(r'^# (CONFIG_\w+) is not set$', text, re.M)})
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-archive', type=Path, required=True)
    parser.add_argument('--source-root', type=Path, required=True,
                        help='Already extracted, unchanged linux-6.13.8 tree; all archive entries verified')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--fragment', type=Path, default=Path(__file__).with_name('linux-mm-diagnostic.config'))
    parser.add_argument('--jobs', type=int, default=16)
    parser.add_argument('--bc', type=Path, required=True)
    parser.add_argument('--image-id', required=True)
    parser.add_argument('--configure-only', action='store_true')
    args = parser.parse_args()
    if not 1 <= args.jobs <= 64:
        parser.error('--jobs must be 1..64')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    source = args.source_root.resolve()
    archive = args.source_archive.resolve()
    fragment = args.fragment.resolve()
    record = {'schema_version': 1, 'kind': 'NEW Linux MM diagnostic baseline',
              'status': 'preparing', 'image_id': args.image_id,
              'started_unix_ns': time.time_ns(), 'source_root': str(source),
              'source_archive': str(archive), 'source_archive_sha256': digest(archive),
              'fragment': str(fragment), 'fragment_sha256': digest(fragment),
              'commands': [], 'tools': {}, 'configure_only': args.configure_only}
    receipt = output / 'build.json'
    env = dict(os.environ)
    env.update(CC='/usr/bin/gcc', HOSTCC='/usr/bin/gcc', LD='/usr/bin/ld',
               KBUILD_BUILD_USER='corten-evaluator', KBUILD_BUILD_HOST='linux-mm-diagnostic',
               KBUILD_BUILD_TIMESTAMP='2026-11-14 00:00:00 UTC', KBUILD_BUILD_VERSION='1',
               SOURCE_DATE_EPOCH='1794614400',
               PATH=str(args.bc.resolve().parent) + ':' + env.get('PATH', ''))
    record['build_environment'] = {key: env[key] for key in ('CC', 'HOSTCC', 'LD', 'PATH',
                                  'KBUILD_BUILD_USER', 'KBUILD_BUILD_HOST', 'KBUILD_BUILD_TIMESTAMP',
                                  'KBUILD_BUILD_VERSION', 'SOURCE_DATE_EPOCH')}

    def command(argv, name):
        item = {'argv': list(map(str, argv)), 'started_unix_ns': time.time_ns(), 'log': name + '.log'}
        record['commands'].append(item)
        receipt.write_text(json.dumps(record, indent=2) + '\n')
        print(name, flush=True)
        with (output / item['log']).open('xb') as log:
            result = subprocess.run(item['argv'], env=env, stdout=log, stderr=subprocess.STDOUT)
        item.update(returncode=result.returncode, ended_unix_ns=time.time_ns())
        if result.returncode:
            raise RuntimeError(f'{name} exited {result.returncode}')

    try:
        if record['source_archive_sha256'] != SOURCE_SHA:
            raise RuntimeError('wrong pinned source archive')
        # Validate original bytes/modes/links before make; no guessed source identity.
        count, tree = 0, hashlib.sha256()
        with tarfile.open(archive, 'r|xz') as tar:
            for member in tar:
                parts = Path(member.name).parts
                if not parts or parts[0] != 'linux-6.13.8' or '..' in parts:
                    raise RuntimeError('unsafe/unexpected source archive path')
                relative = Path(*parts[1:])
                path = source / relative
                if member.isfile():
                    expected = hashlib.sha256(tar.extractfile(member).read()).hexdigest()
                    if path.is_symlink() or digest(path) != expected:
                        raise RuntimeError('source bytes differ: ' + str(relative))
                    if (path.stat().st_mode & 0o777) != (member.mode & 0o777):
                        raise RuntimeError('source mode differs: ' + str(relative))
                    tree.update((str(relative) + '\0' + expected + '\n').encode())
                    count += 1
                elif member.issym():
                    if not path.is_symlink() or os.readlink(path) != member.linkname:
                        raise RuntimeError('source symlink differs: ' + str(relative))
                elif not member.isdir():
                    raise RuntimeError('unsupported archive member')
        record.update(source_files_verified=count, source_file_identity_sha256=tree.hexdigest())
        for executable in ('gcc', 'ld', 'as', 'make', 'gdb', 'flex', 'bison', 'bc'):
            path = shutil.which(executable, path=env['PATH'])
            if not path:
                raise RuntimeError('missing build tool: ' + executable)
            resolved = str(Path(path).resolve())
            version = subprocess.run([resolved, '--version'], env=env, capture_output=True, text=True)
            record['tools'][executable] = {'path': resolved, 'sha256': digest(resolved),
                                           'version': (version.stdout or version.stderr).splitlines()[0]}
        cc1 = subprocess.check_output(['/usr/bin/gcc', '-print-prog-name=cc1'], env=env, text=True).strip()
        record['tools']['cc1'] = {'path': cc1, 'sha256': digest(cc1)}
        build = output / 'objects'
        build.mkdir()
        base = ['make', '-C', source, 'O=' + str(build)]
        command(base + ['x86_64_defconfig'], '01-defconfig')
        command([source / 'scripts/kconfig/merge_config.sh', '-m', '-O', build,
                 build / '.config', fragment], '02-merge')
        command(base + ['olddefconfig'], '03-olddefconfig')
        actual = config_values((build / '.config').read_text())
        required = config_values(fragment.read_text())
        mismatches = {key: {'required': value, 'actual': actual.get(key, 'n')}
                      for key, value in required.items() if actual.get(key, 'n') != value}
        record.update(config_sha256=digest(build / '.config'), config_mismatches=mismatches)
        if mismatches:
            raise RuntimeError('resolved configuration differs from explicit fragment')
        if not args.configure_only:
            command(base + ['-j' + str(args.jobs), 'bzImage', 'vmlinux'], '04-build')
            products = {'vmlinux': build / 'vmlinux', 'bzImage': build / 'arch/x86/boot/bzImage',
                        'config': build / '.config', 'System.map': build / 'System.map'}
            record['products'] = {name: {'path': str(path), 'bytes': path.stat().st_size,
                                        'sha256': digest(path)} for name, path in products.items()}
            notes = subprocess.check_output(['readelf', '-n', str(build / 'vmlinux')], text=True)
            record['elf_build_id'] = re.search(r'Build ID: (\w+)', notes).group(1)
        record['status'] = 'configured' if args.configure_only else 'built'
    except Exception as error:
        record.update(status='failed', error=str(error))
    finally:
        record['ended_unix_ns'] = time.time_ns()
        receipt.write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps({'status': record['status'], 'receipt': str(receipt), 'error': record.get('error')}))
    return int(record['status'] == 'failed')


if __name__ == '__main__':
    raise SystemExit(main())
