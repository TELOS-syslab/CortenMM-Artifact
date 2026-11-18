#!/usr/bin/env python3
"""Resume a public GHCR layer in bounded parallel ranges; verify its digest."""
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import threading
import time
import urllib.request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--repository', default='telos-syslab/cortenmm-artifact-env')
    parser.add_argument('--registry', choices=['ghcr.io', 'registry-1.docker.io'], default='ghcr.io')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, default=12)
    parser.add_argument('--digest', help='Layer digest; default is the largest layer')
    args = parser.parse_args()
    if not 1 <= args.workers <= 32:
        parser.error('--workers must be between 1 and 32')
    layers = json.loads(args.manifest.read_text())['layers']
    layer = next(x for x in layers if x['digest'] == args.digest) if args.digest else max(layers, key=lambda x: x['size'])
    size, expected = layer['size'], layer['digest'].split(':', 1)[1]
    args.output.mkdir(parents=True, exist_ok=True)
    dest = args.output / expected
    state = dest.with_suffix('.ranges.json')
    chunk_size = 64 * 1024 * 1024
    count = (size + chunk_size - 1) // chunk_size
    if state.exists():
        progress = json.loads(state.read_text())
        if progress['digest'] != expected or progress['size'] != size or progress['chunk_size'] != chunk_size:
            raise ValueError('Resume metadata does not match requested layer')
        done = set(progress['done'])
        if not dest.exists() or dest.stat().st_size != size:
            raise ValueError('Resume data file missing or wrong size')
    else:
        done = set()
    fd = os.open(dest, os.O_RDWR | os.O_CREAT, 0o644)
    os.ftruncate(fd, size)
    lock = threading.Lock()
    started = time.monotonic()
    def checkpoint():
        tmp = state.with_suffix('.tmp')
        tmp.write_text(json.dumps({'digest': expected, 'size': size, 'chunk_size': chunk_size, 'done': sorted(done)}))
        tmp.replace(state)
    def download(index):
        start, end = index * chunk_size, min((index + 1) * chunk_size, size) - 1
        for attempt in range(8):
            try:
                auth = 'https://ghcr.io/token?service=ghcr.io' if args.registry == 'ghcr.io' else 'https://auth.docker.io/token?service=registry.docker.io'
                token_url = auth + '&scope=repository:' + args.repository + ':pull'
                with urllib.request.urlopen(token_url, timeout=60) as response:
                    token = json.load(response)['token']
                request = urllib.request.Request('https://' + args.registry + '/v2/' + args.repository + '/blobs/sha256:' + expected,
                    headers={'Authorization': 'Bearer ' + token, 'Range': f'bytes={start}-{end}'})
                with urllib.request.urlopen(request, timeout=90) as response:
                    if response.status != 206 or response.headers.get('Content-Range') != f'bytes {start}-{end}/{size}':
                        raise ValueError('Registry did not return the requested exact byte range')
                    position = start
                    while True:
                        data = response.read(1024 * 1024)
                        if not data:
                            break
                        if position + len(data) > end + 1:
                            raise ValueError('Response exceeds requested range')
                        view = memoryview(data)
                        while view:
                            written = os.pwrite(fd, view, position)
                            position += written
                            view = view[written:]
                    if position != end + 1:
                        raise ValueError('Truncated range')
                # Data reaches disk before the checkpoint marks a range durable.
                os.fdatasync(fd)
                with lock:
                    done.add(index)
                    checkpoint()
                    print(f'{len(done)}/{count} ranges complete ({time.monotonic() - started:.0f}s)', flush=True)
                return
            except Exception as error:
                if attempt == 7:
                    raise
                print(f'Range {index}: retry {attempt + 1}: {type(error).__name__}: {error}', flush=True)
                time.sleep(min(2 ** attempt, 10))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as executor:
            list(executor.map(download, (x for x in range(count) if x not in done)))
    finally:
        os.close(fd)
    actual = hashlib.file_digest(dest.open('rb'), 'sha256').hexdigest()
    if actual != expected:
        # Never allow an unverified blob to be imported as an image layer.
        raise ValueError(f'SHA-256 mismatch: expected {expected}, got {actual}')
    dest.with_suffix('.verified').write_text(expected + '\n')
    print(f'Verified sha256:{expected} ({size} bytes)', flush=True)

if __name__ == '__main__':
    main()
