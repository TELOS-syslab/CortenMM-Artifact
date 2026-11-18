#!/usr/bin/env python3
"""Preserve a finished profiling build and its source snapshot before another build."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tarfile


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(1024**2),b''):h.update(chunk)
    return h.hexdigest()


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--tree',type=Path,required=True)
    ap.add_argument('--output',type=Path,required=True)
    ap.add_argument('--archive',type=Path,required=True)
    a=ap.parse_args()
    tree=a.tree.resolve()
    a.output.mkdir(parents=True,exist_ok=False)
    paths=[]
    for suffix in ('iso','elf'):
        dest=a.output/f'kernel.{suffix}'
        shutil.copyfile(tree/f'target/osdk/asterinas-osdk-bin.{suffix}',dest)
        paths.append(dest)
    for name in ('Cargo.lock','Cargo.toml'):
        dest=a.output/name
        shutil.copyfile(tree/f'target/osdk/asterinas-run-base/{name}',dest)
        paths.append(dest)
    entries=subprocess.check_output(['git','ls-files','-co','--exclude-standard','-z','--','.'],cwd=tree).split(b'\0')
    snapshot=a.output/'source.tar.gz'
    with snapshot.open('wb') as stream,gzip.GzipFile(filename='',mode='wb',fileobj=stream,mtime=0) as compressed:
        with tarfile.open(fileobj=compressed,mode='w') as tar:
            for name in sorted({x.decode() for x in entries if x}):
                path=tree/name
                if not path.exists() and not path.is_symlink():continue
                info=tar.gettarinfo(str(path),arcname=f'{tree.name}/{name}')
                info.uid=info.gid=info.mtime=0
                info.uname=info.gname=''
                if info.isfile():
                    with path.open('rb') as source:tar.addfile(info,source)
                else:tar.addfile(info)
    paths.append(snapshot)
    manifest=dict(profile='release-lto',features=['breakdown_counters','artifact_busy_poll','lazy_tlb_flush_on_unmap'],
        files=[dict(path=str(p.resolve()),bytes=p.stat().st_size,sha256=digest(p)) for p in paths+[a.archive]])
    (a.output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')


if __name__=='__main__':main()
