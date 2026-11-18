#!/usr/bin/env python3
"""Verify a mounted recovery payload without requiring tools inside its image."""
import argparse
import json
import os
from pathlib import Path
import tarfile

from inventory import EXTRA_FILES, OPTIONAL_FILES, ROOTS, entry


def verify_archive(root, archive):
    """Check all runtime files/symlinks against the portable export itself."""
    count = 0
    total = 0
    with tarfile.open(archive, "r|gz") as stream:
        for member in stream:
            relative = Path(member.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Unsafe archive member: {member.name}")
            path = root / relative
            if member.isdir():
                if not path.is_dir() or path.is_symlink():
                    raise ValueError(f"Missing runtime directory: {member.name}")
                continue
            actual = entry(path)
            expected = {"path": str(path), "mode": oct(member.mode & 0o7777)}
            if member.issym():
                expected["symlink"] = member.linkname
            elif member.isfile():
                source = stream.extractfile(member)
                with path.open('rb') as actual_stream:
                    while True:
                        expected_bytes = source.read(1024 * 1024)
                        actual_bytes = actual_stream.read(1024 * 1024)
                        if actual_bytes != expected_bytes:
                            raise ValueError(f"Runtime content mismatch: {member.name}")
                        if not expected_bytes:
                            break
                expected.update(size=member.size)
                total += member.size
            else:
                raise ValueError(f"Unsupported portable archive member: {member.name}")
            if actual != expected:
                raise ValueError(f"Runtime content/mode mismatch: {member.name}")
            count += 1
    return {"status": "passed", "archive": str(archive), "files": count, "regular_file_bytes": total}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--lock", type=Path, default=Path(__file__).with_name("payload.lock.json"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime-archive", type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    files = []

    def record(path):
        item = entry(path)
        if item is not None:
            item["path"] = "/" + str(path.relative_to(root))
            files.append(item)

    for source in ROOTS:
        mounted = root / str(source).lstrip("/")
        if not mounted.is_dir():
            raise ValueError(f"Missing payload directory: {source}")
        for folder, directories, names in os.walk(mounted):
            if ".git" in directories:
                directories.remove(".git")
            directory = Path(folder)
            for name in names + [name for name in directories if (directory / name).is_symlink()]:
                record(directory / name)
    for source in EXTRA_FILES + OPTIONAL_FILES:
        mounted = root / str(source).lstrip("/")
        if mounted.exists():
            record(mounted)
        elif source in EXTRA_FILES:
            raise ValueError(f"Missing required payload file: {source}")
    files.sort(key=lambda item: item["path"])
    actual = {
        "schema_version": 1,
        "file_count": len(files),
        "regular_file_bytes": sum(item.get("size", 0) for item in files),
    }
    expected = json.loads(args.lock.read_text())
    report = {"status": "passed" if actual == expected else "failed", "actual": actual, "expected": expected}
    if args.runtime_archive:
        report["runtime"] = verify_archive(root, args.runtime_archive)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return int(actual != expected)


if __name__ == "__main__":
    raise SystemExit(main())
