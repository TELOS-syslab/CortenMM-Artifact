#!/usr/bin/env python3
"""Build a staged RadixVM tree with hash-pinned GCC in an ephemeral container."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_vm import terminate_group


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("dependencies", type=Path)
    p.add_argument("--image", default="ghcr.io/telos-syslab/cortenmm-artifact-env:v4.1")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--timeout", type=float, default=1800)
    a = p.parse_args()
    if not 1 <= a.jobs <= 4 or a.timeout <= 0:
        p.error("Require 1–4 jobs and a positive timeout")
    source, dependencies = a.source.resolve(), a.dependencies.resolve()
    staging = json.loads((source / "staging.json").read_text())
    if staging["system"] != "radixvm" or (source / "o.qemu").exists():
        p.error("Require a fresh staged RadixVM tree with no prior build output")
    packages = json.loads(Path(__file__).with_name("gcc48-packages.json").read_text())
    for entry in packages:
        if hashlib.sha256((dependencies / entry["filename"]).read_bytes()).hexdigest() != entry["sha256"]:
            p.error("Compiler package checksum mismatch: " + entry["filename"])
    container_name = "corten-radix-build-" + str(os.getpid())
    script = ('for name in "$@"; do dpkg-deb -x "/dependencies/$name" /; done\n'
              'gcc-4.8 -v\ng++-4.8 -v\nld --version\n'
              'cd /source\nexec make -j' + str(a.jobs) + ' PYTHON=python3 CC=gcc-4.8 CXX=g++-4.8')
    launch = ["podman", "run", "--rm", "--pull=never", "--name", container_name,
              "--entrypoint", "/bin/bash", "-v", str(source) + ":/source:rw",
              "-v", str(dependencies) + ":/dependencies:ro", a.image,
              "-euc", script, "build-radixvm", *[entry["filename"] for entry in packages]]
    record = {"started_unix": time.time(), "launch": launch, "source": str(source),
              "staging_patch_sha256": staging["staging_patch_sha256"], "packages": packages,
              "image": json.loads(subprocess.check_output(["podman", "image", "inspect", a.image])),
              "status": "starting"}
    proc = None
    try:
        with (source / "build.log").open("xb") as log:
            proc = subprocess.Popen(launch, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            record["exit_code"] = proc.wait(timeout=a.timeout)
        kernel = source / "o.qemu/kernel.elf"
        if record["exit_code"] != 0 or not kernel.exists():
            raise RuntimeError("RadixVM build failed; see build.log")
        record["kernel_sha256"] = hashlib.sha256(kernel.read_bytes()).hexdigest()
        record["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        record["status"] = "error"
        record["error"] = f"{type(error).__name__}: {error}"
    finally:
        if proc is not None and proc.poll() is None:
            # Podman's client and container may use distinct process groups.
            subprocess.run(["podman", "stop", "--time", "5", container_name], timeout=15,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            terminate_group(proc)
        record["elapsed_seconds"] = time.time() - record["started_unix"]
        if (source / "build.log").exists():
            record["log_sha256"] = hashlib.sha256((source / "build.log").read_bytes()).hexdigest()
        (source / "build.json").write_text(json.dumps(record, indent=2) + "\n")
    print(record["status"], source / "build.json")
    return 0 if record["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
