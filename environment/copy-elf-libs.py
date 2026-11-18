#!/usr/bin/env python3
"""Copy the transitive ELF dependencies from the pinned legacy runtime."""
import argparse
from pathlib import Path
import re
import shutil
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--library-dir', type=Path, required=True)
parser.add_argument('--destination', type=Path, required=True)
parser.add_argument('binaries', nargs='+', type=Path)
args = parser.parse_args()
args.destination.mkdir(parents=True, exist_ok=True)
pending = list(args.binaries)
seen = set()
while pending:
    binary = pending.pop()
    if binary in seen:
        continue
    seen.add(binary)
    result = subprocess.run(['readelf', '-d', str(binary)], text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f'Cannot inspect ELF dependencies of {binary}: {result.stderr}')
    for name in re.findall(r'\(NEEDED\).*\[([^\]]+)\]', result.stdout):
        source = args.library_dir / name
        if not source.is_file():
            raise FileNotFoundError(f'{binary} requires missing pinned library {name}')
        target = args.destination / name
        if not target.exists():
            shutil.copy2(source, target, follow_symlinks=True)
        pending.append(source)
