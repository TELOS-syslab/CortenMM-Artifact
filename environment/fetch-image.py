#!/usr/bin/env python3
"""Fetch legacy image into containers/image's dir transport, retaining ranges."""
import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--skip-largest', action='store_true')
    parser.add_argument('--source', choices=['legacy', 'base'], default='legacy')
    parser.add_argument('--assemble-only', action='store_true')
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    manifest_path = here / (args.source + '-manifest.json')
    manifest = json.loads(manifest_path.read_text())
    root = here / ('cache' if args.source == 'legacy' else 'cache-base')
    blobs = root / 'blobs' / 'sha256'
    blobs.mkdir(parents=True, exist_ok=True)
    layers = {layer['digest']: layer for layer in manifest['layers']}
    largest = max(layers, key=lambda key: layers[key]['size'])
    def download(digest):
        name = digest.split(':', 1)[1]
        if (blobs / (name + '.verified')).exists():
            return
        subprocess.run([sys.executable, str(here / 'fetch-layer.py'), '--manifest', str(manifest_path),
            '--output', str(blobs), '--digest', digest, '--workers', '3',
            '--registry', 'ghcr.io' if args.source == 'legacy' else 'registry-1.docker.io',
            '--repository', 'telos-syslab/cortenmm-artifact-env' if args.source == 'legacy' else 'asterinas/kernel-dev'], check=True)
    if not args.assemble_only:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(download, [key for key in layers if not (args.skip_largest and key == largest)]))
    if args.skip_largest:
        return
    # All bytes are verified before an image directory becomes importable.
    for digest, layer in layers.items():
        name = digest.split(':', 1)[1]
        blob = blobs / name
        if blob.stat().st_size != layer['size'] or hashlib.file_digest(blob.open('rb'), 'sha256').hexdigest() != name:
            raise ValueError('Invalid blob: ' + digest)
        link = root / name
        if not link.exists():
            link.symlink_to(Path('blobs/sha256') / name)
    config = (here / (args.source + '-config.json')).read_bytes()
    config_name = manifest['config']['digest'].split(':', 1)[1]
    if hashlib.sha256(config).hexdigest() != config_name:
        raise ValueError('Invalid image configuration')
    (root / config_name).write_bytes(config)
    (root / 'version').write_text('Directory Transport Version: 1.1\n')
    (root / 'manifest.json').write_bytes(manifest_path.read_bytes())
    print('Verified image directory:', root)
    print('Import with: podman pull dir:' + str(root))

if __name__ == '__main__':
    main()
