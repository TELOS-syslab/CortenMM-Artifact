#!/usr/bin/env python3
"""Check exported paths, modes, sizes and symlinks against the payload layout."""
import concurrent.futures
import json
from pathlib import Path
import sys
import tarfile

folder = Path(sys.argv[1])
inventory = json.loads(Path(sys.argv[2]).read_text())
def check_archive(name):
    files = {}
    with tarfile.open(folder/name, 'r|gz') as archive:
        for member in archive:
            path = '/' + member.name.lstrip('./')
            item = {'path':path, 'mode':oct(member.mode & 0o7777)}
            if member.issym():
                item['symlink'] = member.linkname
            elif member.islnk():
                linked = files['/' + member.linkname.lstrip('./')]
                item.update(size=linked['size'])
            elif member.isfile():
                item.update(size=member.size)
            else:
                continue
            files[path] = item
    return files
with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
    parts = list(pool.map(check_archive, ['workloads.tar.gz','linux-corpus.tar.gz','linux-baseline.tar.gz']))
actual = {path:item for part in parts for path,item in part.items()}
expected = {item['path']:item for item in inventory['files']}
if actual != expected:
    different = [path for path in sorted(actual.keys() | expected.keys()) if actual.get(path) != expected.get(path)]
    raise SystemExit('Export mismatch: '+repr(different[:30]))
print(f'All {len(actual)} exported paths/modes/sizes match the expected payload layout.')
