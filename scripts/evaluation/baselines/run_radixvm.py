#!/usr/bin/env python3
"""Bound one RadixVM trial, validate native output and terminate only its VM."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import socket
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_vm import artifact_hashes, pin_vcpus, qmp_command, terminate_group


def guest_command(workload, threads, contention="low", mapping="unfixed"):
    if workload == "metis":
        return f"./metis_wrmem -s 1600 -p {threads} -a 8388608"
    if workload in ("mmap", "mmap_pf"):
        mode = f"fixed {int(contention == 'high')}" if mapping == "fixed" or contention == "high" else "unfixed"
        return f"./s_{workload} {mode} {threads}"
    binary = "munmap_v" if workload == "munmap_virt" else workload
    return f"./s_{binary} {int(contention == 'high')} {threads}"


def qmp_tsc_frequency(stream, cpu):
    """Read KVM's guest TSC frequency, preserving unsupported-query evidence."""
    stream.write(json.dumps({"execute": "qom-get", "arguments": {
        "path": cpu["qom-path"], "property": "tsc-frequency"}}).encode() + b"\n")
    stream.flush()
    while True:
        reply = json.loads(stream.readline())
        if "event" not in reply:
            return reply


def validate_output(output, workload, threads):
    if workload == "metis":
        rows = re.findall(rb"(?:^|[\r\n])" + str(threads).encode() + rb",[ \t]*(\d+)(?=\r?\n)", output)
        if len(rows) != 1 or int(rows[0]) <= 0:
            raise ValueError("Expected one positive native Metis millisecond row for requested thread count")
        return {"threads": threads, "milliseconds": int(rows[0]), "jobs_per_minute": 60000 / int(rows[0]),
                "configured_tsc_hz": 2250000000, "timebase_calibrated": False}
    counts = re.findall(rb"RESULTS of (\d+) threads", output)
    rows = re.findall(rb"Avg Lat \(ns\):([^\r\n]+)", output)
    if counts != [str(threads).encode()] or len(rows) != 1:
        raise ValueError("Expected one complete micro result for requested thread count")
    latencies = [int(value) for value in rows[0].split()]
    if len(latencies) != 32 or min(latencies) <= 0:
        raise ValueError("Expected exactly 32 positive latency positions")
    return {"threads": threads, "latency_ns": latencies, "configured_tsc_hz": 2250000000,
            "timebase_calibrated": False,
            "throughput_ops_per_us_last16": threads * 1000 / (sum(latencies[-16:]) / 16)}


def run_trial(launch, cwd, output, command, workload, threads, cpus, qmp_port,
              artifacts, boot_timeout=300, timeout=600):
    output.mkdir(parents=True, exist_ok=False)
    record = {"schema_version": 1, "system": "radixvm", "status": "starting",
              "launch": launch, "guest_command": command, "threads": threads,
              "cpus": cpus, "cwd": str(cwd), "started_unix": time.time(),
              "host": list(os.uname()), "allowed_cpus": sorted(os.sched_getaffinity(0)),
              "artifacts": artifact_hashes(artifacts), "boot_timeout_seconds": boot_timeout,
              "workload_timeout_seconds": timeout, "completion_semantics": "native output validation; shell has no exit-status expansion"}
    token = "RADIX_DONE_" + uuid.uuid4().hex[:16]
    line = command + "; echo " + token + "\n"
    if len(line.encode()) >= 100:
        raise ValueError("Command exceeds RadixVM shell's 100-byte buffer")
    marker = re.compile(rb"(?:^|[\r\n])" + token.encode() + rb"\r?\n")
    prompt = re.compile(rb"(?:^|[\r\n])\$ ?$")
    failure = re.compile(rb"(?:panic:|Abort\.|exec [^\r\n]+ failed|assertion failed)", re.I)
    proc = None
    started = time.monotonic()
    deadline = started + boot_timeout
    sent = False
    workload_started = None
    transcript = b""
    try:
        with (output / "serial.log").open("xb") as log, selectors.DefaultSelector() as selector:
            proc = subprocess.Popen(launch, cwd=cwd, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True)
            selector.register(proc.stdout, selectors.EVENT_READ)
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError("workload timeout" if sent else "boot timeout")
                ready = selector.select(min(1, max(0, deadline - time.monotonic())))
                if not ready:
                    if proc.poll() is not None:
                        raise RuntimeError("VM exited without validated completion")
                    continue
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("Console closed without validated completion")
                log.write(chunk)
                log.flush()
                transcript += chunk
                if failure.search(transcript):
                    raise RuntimeError("Guest reported panic, abort, assertion or exec failure")
                if not sent and prompt.search(transcript):
                    if qmp_port:
                        with socket.create_connection(("127.0.0.1", qmp_port), timeout=10) as sock:
                            with sock.makefile("rwb") as stream:
                                json.loads(stream.readline())
                                qmp_command(stream, "qmp_capabilities")
                                record["kvm"] = qmp_command(stream, "query-kvm")
                                record["qmp_version"] = qmp_command(stream, "query-version")
                                record["qmp_cpus"] = qmp_command(stream, "query-cpus-fast")
                                record["qmp_guest_tsc_frequency"] = qmp_tsc_frequency(stream, record["qmp_cpus"][0])
                        if not record["kvm"].get("enabled"):
                            raise RuntimeError("KVM acceleration is required")
                        record["cpu_mapping"] = pin_vcpus(qmp_port, cpus)
                    record["boot_seconds"] = time.monotonic() - started
                    record["workload_started_unix"] = time.time()
                    workload_started = time.monotonic()
                    proc.stdin.write(line.encode())
                    proc.stdin.flush()
                    sent = True
                    transcript = b""
                    deadline = time.monotonic() + timeout
                elif sent and marker.search(transcript):
                    record["measurement"] = validate_output(transcript, workload, threads)
                    record["workload_wall_seconds"] = time.monotonic() - workload_started
                    record["status"] = "passed"
                    break
    except (Exception, KeyboardInterrupt) as error:
        record["status"] = "error"
        record["error"] = f"{type(error).__name__}: {error}"
    finally:
        if proc is not None:
            terminate_group(proc)
            record["launcher_exit_code"] = proc.returncode
            proc.stdin.close()
            proc.stdout.close()
        record["elapsed_seconds"] = time.monotonic() - started
        record["serial_sha256"] = hashlib.sha256((output / "serial.log").read_bytes()).hexdigest()
        (output / "result.json").write_text(json.dumps(record, indent=2) + "\n")
    return record


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--workload", choices=["mmap", "mmap_pf", "pf", "munmap", "munmap_virt", "metis"], required=True)
    p.add_argument("--threads", type=int, required=True)
    p.add_argument("--cpus", type=int, required=True)
    p.add_argument("--memory", default="64G")
    p.add_argument("--contention", choices=["low", "high"], default="low")
    p.add_argument("--mapping", choices=["unfixed", "fixed"], default="unfixed",
                   help="mmap/mmap_pf mapping mode; high contention always uses fixed")
    p.add_argument("--cpu-model", default="default", help="QEMU CPU model; default preserves historical launch")
    p.add_argument("--qmp-port", type=int, required=True)
    p.add_argument("--qemu", default="qemu-system-x86_64")
    p.add_argument("--timeout", type=float, default=600)
    p.add_argument("--boot-timeout", type=float, default=300)
    a = p.parse_args()
    if not 1 <= a.threads <= a.cpus or min(a.timeout, a.boot_timeout) <= 0:
        p.error("Require 1 <= threads <= cpus and positive timeouts")
    kernel = a.kernel.resolve(strict=True)
    command = guest_command(a.workload, a.threads, a.contention, a.mapping)
    launch = [a.qemu, "-enable-kvm", "-machine", "q35,kernel-irqchip=split",
              "-smp", str(a.cpus), "-m", a.memory, "-display", "none",
              "-serial", "stdio", "-monitor", "none", "-no-reboot", "-net", "none",
              "-qmp", f"tcp:127.0.0.1:{a.qmp_port},server=on,wait=off", "-kernel", str(kernel)]
    if a.cpu_model != "default":
        launch.extend(["-cpu", a.cpu_model])
    artifacts = [kernel]
    qemu_path = shutil.which(a.qemu)
    if not qemu_path:
        p.error("QEMU executable not found")
    artifacts.append(Path(qemu_path))
    for name in ("staging.json", "staging.patch", "build.json"):
        path = kernel.parent.parent / name
        if path.exists():
            artifacts.append(path)
    result = run_trial(launch, kernel.parent, a.output.resolve(), command, a.workload,
                       a.threads, a.cpus, a.qmp_port, artifacts, a.boot_timeout, a.timeout)
    print(json.dumps({key: result[key] for key in ("status", "elapsed_seconds")}))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
