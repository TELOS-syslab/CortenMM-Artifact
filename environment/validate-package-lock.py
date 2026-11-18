#!/usr/bin/env python3
"""Check the installed package set against every resolved version pin."""
from pathlib import Path
import subprocess
import sys

lock = Path(sys.argv[1])
expected = dict(line.split('=',1) for line in lock.read_text().splitlines() if line)
for package, version in expected.items():
    actual = subprocess.check_output(['dpkg-query','-W','-f=${Version}',package],text=True)
    if actual != version:
        raise SystemExit(f'{package}: {actual} != {version}')
print(f'All {len(expected)} pinned Ubuntu package versions match.')
