#!/usr/bin/env python3
"""Create/extract a private ext2 results disk without host mounts or root access."""

import argparse
import hashlib
import json
from pathlib import Path
import os
import shutil
import subprocess
import tempfile


def tool(name):
    found = shutil.which(name, path=os.environ.get("PATH", "") + ":/usr/sbin:/sbin")
    if not found:
        raise RuntimeError(f"{name} is required; install e2fsprogs in the artifact environment")
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    create = commands.add_parser("create")
    create.add_argument("image", type=Path)
    create.add_argument("--size-mib", type=int, default=2048)
    extract = commands.add_parser("extract")
    extract.add_argument("image", type=Path)
    extract.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.action == "create":
        mkfs = tool("mkfs.ext2")
        if args.size_mib < 16:
            parser.error("Disk must be at least 16 MiB")
        args.image.parent.mkdir(parents=True, exist_ok=True)
        with args.image.open("xb") as stream:
            stream.truncate(args.size_mib * 1024 * 1024)
        subprocess.run([mkfs, "-q", "-F", "-L", "corten-results", str(args.image)], check=True)
        print(args.image)
        return
    if args.output.exists():
        parser.error("Refusing to overwrite an existing output directory")
    debugfs = tool("debugfs")
    # Refuse corrupt or unclean raw output rather than silently reporting a partial extraction.
    subprocess.run([tool("e2fsck"), "-fn", str(args.image)], check=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.mkdir()
    # Keep debugfs command parsing independent of user-supplied path quoting.
    with tempfile.TemporaryDirectory(prefix="corten-extract-") as temp:
        temp = Path(temp)
        (temp / "image").symlink_to(args.image.resolve())
        (temp / "destination").symlink_to(args.output.resolve(), target_is_directory=True)
        proc = subprocess.run([debugfs, "-R", "rdump / destination", "image"], cwd=temp,
                              capture_output=True, text=True)
    (args.output / "debugfs.log").write_text(proc.stdout + proc.stderr)
    if proc.returncode or "File not found" in proc.stderr or "Command not found" in proc.stderr:
        raise RuntimeError(f"debugfs extraction failed: {proc.stderr}")
    files = []
    for path in sorted(args.output.rglob("*")):
        if path.is_symlink():
            raise RuntimeError(f"Unexpected symlink in collected results: {path}")
        if path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            files.append({"path": str(path.relative_to(args.output)), "bytes": path.stat().st_size,
                          "sha256": digest.hexdigest()})
    (args.output / "extraction.json").write_text(json.dumps({"schema_version": 1,
        "image": str(args.image.resolve()), "files": files}, indent=2) + "\n")
    print(f"Extracted {len(files)} files to {args.output}")


if __name__ == "__main__":
    main()
