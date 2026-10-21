#!/usr/bin/env python3
"""Add an explicitly inferred dependency to a fresh isolated NrOS source copy."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("destination", type=Path)
    p.add_argument("node_archive", type=Path)
    a = p.parse_args()
    manifest = json.loads(Path(__file__).with_name("nros-dependencies.json").read_text())
    sha = hashlib.sha256(a.node_archive.read_bytes()).hexdigest()
    if sha != manifest["node_replication"]["archive_sha256"]:
        p.error("Node replication archive checksum mismatch")
    subprocess.run([sys.executable, str(Path(__file__).with_name("stage.py")),
                    "NrOS", str(a.destination)], check=True)
    destination = a.destination.resolve() / "lib/node-replication"
    destination.mkdir(parents=True, exist_ok=True)
    files = {}
    prefix = "node-replication-" + manifest["node_replication"]["revision"]
    with tarfile.open(a.node_archive) as archive:
        for entry in archive.getmembers():
            parts = PurePosixPath(entry.name).parts
            if not parts or parts[0] != prefix or ".." in parts:
                raise ValueError("Unexpected archive path: " + entry.name)
            if len(parts) == 1:
                continue
            path = destination.joinpath(*parts[1:])
            if entry.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif entry.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                data = archive.extractfile(entry).read()
                with path.open("xb") as output:
                    output.write(data)
                path.chmod(entry.mode & 0o777)
                files[str(path.relative_to(destination))] = hashlib.sha256(data).hexdigest()
            else:
                raise ValueError("Unsupported archive entry: " + entry.name)
    manifest.update(node_files=files, original_benchmark_producer="unresolved; missing map executable/source",
                    built=False, paper_reproduction=False)
    (a.destination / "reconstruction.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Staged inferred upstream dependency; exact artifact revision and paper producer remain unproven")


if __name__ == "__main__":
    main()
