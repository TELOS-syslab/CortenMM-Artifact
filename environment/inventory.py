#!/usr/bin/env python3
"""Inventory recovered benchmark payloads inside the artifact container."""
import argparse
import json
import os
from pathlib import Path
import subprocess

ROOTS = [Path('/root/mm-scalability-benchmark'), Path('/root/linux-2.6.35')]
EXTRA_FILES = [Path('/root/linux-6.13.8/bzImage')]
OPTIONAL_FILES = [Path('/root/linux-6.13.8/.config')]

def command(argv):
    proc = subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    return {'command': argv, 'returncode': proc.returncode, 'output': proc.stdout.strip()}

def entry(path):
    stat = path.lstat()
    item = {'path': str(path), 'mode': oct(stat.st_mode & 0o7777)}
    if path.is_symlink():
        item['symlink'] = os.readlink(path)
    elif path.is_file():
        item.update(size=stat.st_size)
    else:
        return None
    return item

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True)
    parser.add_argument('--write-lock')
    parser.add_argument('--check-lock')
    args = parser.parse_args()
    files, repositories, missing = [], [], []
    for root in ROOTS:
        if not root.is_dir():
            missing.append(str(root))
            continue
        for folder, directories, names in os.walk(root):
            directory = Path(folder)
            if '.git' in directories:
                repositories.append({
                    'path': str(directory),
                    'branch': command(['git', '-C', str(directory), 'branch', '--show-current']),
                    'status': command(['git', '-C', str(directory), 'status', '--short']),
                })
                directories.remove('.git')
            for name in sorted(names + [x for x in directories if (directory / x).is_symlink()]):
                item = entry(directory / name)
                if item:
                    files.append(item)
    for path in EXTRA_FILES:
        if path.exists():
            files.append(entry(path))
        else:
            missing.append(str(path))
    optional_missing = []
    for path in OPTIONAL_FILES:
        if path.exists():
            files.append(entry(path))
        else:
            optional_missing.append(str(path))
    result = {
        'optional_missing': optional_missing,
        'schema_version': 1,
        'os_release': Path('/etc/os-release').read_text(),
        'packages': command(['dpkg-query', '-W', '-f=${Package}\t${Version}\n']),
        'repositories': repositories, 'missing': missing,
        'files': sorted(files, key=lambda item: item['path']),
    }
    Path(args.output).write_text(json.dumps(result, indent=2) + '\n')
    payload_lock = {
        'schema_version': 1,
        'file_count': len(result['files']),
        'regular_file_bytes': sum(item.get('size', 0) for item in result['files']),
    }
    if args.write_lock:
        Path(args.write_lock).write_text(json.dumps(payload_lock, indent=2) + '\n')
    if args.check_lock and json.loads(Path(args.check_lock).read_text()) != payload_lock:
        raise ValueError('Recovered payload file count or byte total differs from the expected layout')
    print(json.dumps({'files': len(files), 'repositories': len(repositories), 'missing': missing}))
    return bool(missing)

if __name__ == '__main__':
    raise SystemExit(main())
