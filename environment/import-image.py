#!/usr/bin/env python3
"""Import a verified recovered image directory and restore its public tag."""
import argparse
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('source', choices=['legacy', 'base'])
args = parser.parse_args()
here = Path(__file__).resolve().parent
cache = here / ('cache' if args.source == 'legacy' else 'cache-base')
# Assemble-only performs full byte verification; never import a partial cache.
subprocess.run(['python3', str(here / 'fetch-image.py'), '--source', args.source, '--assemble-only'], check=True)
subprocess.run(['podman', 'pull', 'dir:' + str(cache)], check=True)
manifest = json.loads((here / (args.source + '-manifest.json')).read_text())
image_id = manifest['config']['digest']
lock = json.loads((here / 'images.lock.json').read_text())
entry = lock['legacy' if args.source == 'legacy' else 'development']
subprocess.run(['podman', 'tag', image_id, entry['tag']], check=True)
inspection = json.loads(subprocess.check_output(['podman', 'image', 'inspect', image_id]))[0]
if inspection['Digest'] != entry['manifest']:
    raise ValueError(f"Imported image manifest mismatch: {inspection['Digest']} != {entry['manifest']}")
print(entry['tag'])
