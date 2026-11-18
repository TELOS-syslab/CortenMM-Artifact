#!/usr/bin/env python3
"""Copy tracked baseline files to an isolated build tree; never edit originals."""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess


def main(syscall_converter=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("system", choices=["radixvm", "NrOS"])
    parser.add_argument("destination", type=Path)
    parser.add_argument("--max-cpus", type=int, default=128)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[3]
    source = repo / "baselines" / args.system
    destination = args.destination.resolve()
    if destination.exists() or source in destination.parents:
        parser.error("Destination must be new and outside the original baseline tree")
    if not 1 <= args.max_cpus <= 384:
        parser.error("--max-cpus must be between 1 and 384")
    paths = subprocess.check_output(["git", "-C", str(source), "ls-files", "-z", "--", "."]).split(b"\0")
    destination.mkdir(parents=True)
    entries = []
    for name in filter(None, paths):
        relative = Path(name.decode())
        original, target = source / relative, destination / relative
        if not original.is_file():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, target)
        entries.append({"path": str(relative), "sha256": hashlib.sha256(original.read_bytes()).hexdigest()})
    patches = []

    def replace(path, text):
        target = destination / path
        before = target.read_text()
        target.write_text(text)
        patches.extend(difflib.unified_diff(before.splitlines(True), text.splitlines(True),
                                          fromfile="a/" + path, tofile="b/" + path))

    if args.system == "radixvm":
        param = (destination / "param.h").read_text()
        changed, count = re.subn(r"(#define NCPU\s+)128(\s+// HW_qemu maximum number of CPUs)",
                                 lambda match: match[1] + str(args.max_cpus) + match[2], param)
        if count != 1:
            raise RuntimeError("Expected exactly one QEMU NCPU definition")
        replace("param.h", changed)
        # The syscall generator is the only Python 2 build dependency. Translate
        # print syntax and file() without touching kernel or benchmark behavior.
        original = (destination / "tools/syscalls.py").read_text()
        if syscall_converter is None:
            # Use the source and translation paired in the same artifact revision.
            helper = Path(__file__).with_name('radixvm_syscalls_python3.py')
            relative = helper.relative_to(repo).as_posix()
            revision = subprocess.check_output(
                ["git", "-C", str(repo), "log", "-1", "--format=%H", "--", relative],
                text=True).strip()
            if not revision:
                raise ValueError("Python 3 syscall generator is missing from artifact history")
            def versioned(path):
                return subprocess.check_output(["git", "-C", str(repo), "show", f"{revision}:{path}"])
            if original.encode() != versioned("baselines/radixvm/tools/syscalls.py"):
                raise ValueError("Radix syscall generator changed; review its Python 3 translation")
            if helper.read_bytes() != versioned(relative):
                raise ValueError("Uncommitted change to the paired Python 3 syscall generator")
            converted = helper.read_text()
        else:
            converted = syscall_converter(original)
        replace("tools/syscalls.py", converted.replace('parse(file(fname, "r"))', 'parse(open(fname, "r"))'))
        makefile = (destination / "Makefile").read_text()
        # GCC implicitly includes this glibc header, so -H does not list it.
        # Missing it can cause GCC 4.8's preprocessor to crash with --sysroot.
        needle = "\tmv $@.tmp $@\n"
        if makefile.count(needle) != 1:
            raise RuntimeError("Expected one header-root rename rule")
        replace("Makefile", makefile.replace(needle,
            "\tif test -f /usr/include/stdc-predef.h; then mkdir -p $@.tmp/usr/include; cp /usr/include/stdc-predef.h $@.tmp/usr/include/; fi\n" + needle))
    (destination / "staging.patch").write_text("".join(patches))
    manifest = {"schema_version": 1, "system": args.system, "source": str(source),
                "artifact_commit": subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip(),
                "original_files": entries, "max_cpus": args.max_cpus if args.system == "radixvm" else None,
                "staging_patch_sha256": hashlib.sha256("".join(patches).encode()).hexdigest()}
    (destination / "staging.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(destination)


if __name__ == "__main__":
    main()
