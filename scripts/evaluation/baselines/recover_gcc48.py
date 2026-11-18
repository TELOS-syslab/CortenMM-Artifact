#!/usr/bin/env python3
"""Download hash-pinned historical GCC packages and extract without installing."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import urllib.request


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("destination", type=Path)
    p.add_argument("--proxy", help="Optional HTTP(S) proxy, e.g. http://localhost:32451")
    a = p.parse_args()
    destination = a.destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(Path(__file__).with_name("gcc48-packages.json").read_text())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler(
        {"http": a.proxy, "https": a.proxy}) if a.proxy else urllib.request.ProxyHandler())
    for entry in manifest:
        archive = destination / entry["filename"]
        if not archive.exists():
            with opener.open(entry["url"], timeout=120) as response:
                content = response.read()
            if hashlib.sha256(content).hexdigest() != entry["sha256"]:
                raise RuntimeError("Downloaded package checksum mismatch: " + entry["filename"])
            archive.write_bytes(content)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != entry["sha256"]:
            raise RuntimeError("Cached package checksum mismatch: " + str(archive))
        subprocess.run(["dpkg-deb", "-x", str(archive), str(destination / "gcc48")], check=True)
        print(entry["filename"], entry["sha256"])
    (destination / "gcc48-packages.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
