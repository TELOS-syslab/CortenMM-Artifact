#!/usr/bin/env python3
"""Durable serial archive transport for disposable guests (no external packages)."""
import argparse
import base64
import io
import tarfile
from pathlib import Path

BEGIN = '__BREAKDOWN_ARCHIVE_BEGIN__'
END = '__BREAKDOWN_ARCHIVE_END__'


def export(directory):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz') as tar:
        for p in sorted(directory.iterdir()):
            if p.is_file():
                tar.add(p, arcname=p.name, recursive=False)
    print(BEGIN, flush=True)
    payload = base64.b64encode(stream.getvalue()).decode('ascii')
    for offset in range(0, len(payload), 76):
        print(payload[offset:offset+76])
    print(END, flush=True)


def extract(serial, output):
    # Strip CR from terminal transport but never alter archive bytes.
    lines = serial.replace('\r\n', '\n').splitlines()
    starts = [i for i, s in enumerate(lines) if s == BEGIN]
    if len(starts) != 1:
        raise ValueError('expected one archive begin marker')
    start = starts[0] + 1
    try:
        end = lines.index(END, start)
    except ValueError as exc:
        raise ValueError('truncated serial archive') from exc
    payload = base64.b64decode(''.join(lines[start:end]), validate=True)
    output.mkdir(parents=True, exist_ok=False)
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as tar:
        seen = set()
        for member in tar.getmembers():
            # Only flat regular files are part of this transport protocol.
            name = member.name.removeprefix('./')
            if name in ('', '.') and member.isdir():
                continue
            if not member.isfile() or '/' in name or name in ('.', '..') or name in seen:
                raise ValueError('unsafe/duplicate archive member: ' + member.name)
            seen.add(name)
            with tar.extractfile(member) as source, (output / name).open('xb') as dest:
                while chunk := source.read(1024 * 1024):
                    dest.write(chunk)
    return output


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode', choices=['export', 'extract'])
    ap.add_argument('path', type=Path)
    ap.add_argument('--output', type=Path)
    a = ap.parse_args()
    if a.mode == 'export':
        export(a.path)
    else:
        if a.output is None:
            ap.error('extract requires --output')
        extract(a.path.read_text(), a.output)
