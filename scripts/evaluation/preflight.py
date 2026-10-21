#!/usr/bin/env python3
"""Record the machine and image used for a performance run without changing settings."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


def command(argv):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        return {"argv": argv, "exit_code": proc.returncode,
                "stdout": proc.stdout, "stderr": proc.stderr}
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"argv": argv, "error": str(exc)}


def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runtime", choices=["podman", "docker"], default="podman")
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    record = {"schema_version": 1, "recorded_unix": time.time(),
              "uname": list(os.uname()), "allowed_cpus": sorted(os.sched_getaffinity(0)),
              "cpu_topology": command(["lscpu", "--json"]),
              "meminfo": read("/proc/meminfo"), "cmdline": read("/proc/cmdline"),
              "cpuinfo_sha256": hashlib.sha256((read("/proc/cpuinfo") or "").encode()).hexdigest(),
              "perf_event_paranoid": read("/proc/sys/kernel/perf_event_paranoid"),
              "kptr_restrict": read("/proc/sys/kernel/kptr_restrict"),
              "boost": read("/sys/devices/system/cpu/cpufreq/boost"),
              "smt_active": read("/sys/devices/system/cpu/smt/active"),
              "scaling_governors": sorted({p.read_text().strip() for p in
                  Path("/sys/devices/system/cpu").glob("cpu[0-9]*/cpufreq/scaling_governor")}),
              "image": command([args.runtime, "image", "inspect", args.image]),
              "runtime": command([args.runtime, "version"]),
              "required_tools": {name: shutil.which(name) for name in
                                 [args.runtime, "python3", "git", "perf"]}}
    failures = []
    try:
        with open("/dev/kvm", "rb", buffering=0) as device:
            record["kvm_api_version"] = fcntl.ioctl(device, 0xAE00)
        if record["kvm_api_version"] != 12:
            failures.append("Unexpected KVM API version")
    except OSError as exc:
        record["kvm_error"] = str(exc)
        failures.append("KVM cannot be opened in this execution context")
    if record["image"].get("exit_code") != 0:
        failures.append("Requested image is not inspectable")
    record["failures"] = failures
    record["status"] = "ready" if not failures else "blocked"
    record["note"] = "Readiness is not a performance result or proof of paper comparability."
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(record, stream, indent=2)
        stream.write("\n")
    print(f"{record['status']}: {args.output}")
    return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
