#!/usr/bin/env python3
"""Dedicated opt-in owned Linux RSS VM transport, based on common run_vm.

The original run_vm.py and native Radix dependencies remain byte-identical.
No default runner is replaced; run_guest selects this only for full RSS mode.
"""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import selectors
import signal
import socket
import subprocess
import sys
import time
import uuid

import rss_owned_process as owned


def qmp_command(stream, command):
    stream.write(json.dumps({"execute": command}).encode() + b"\n")
    stream.flush()
    while True:
        line = stream.readline()
        if not line:
            raise RuntimeError("QMP connection closed")
        reply = json.loads(line)
        if "event" in reply:
            continue
        if "error" in reply:
            raise RuntimeError(f"QMP {command}: {reply['error']}")
        return reply["return"]


def pin_vcpus(port, count):
    """Pin vCPUs to available host CPUs, and record the actual mapping."""
    allowed = sorted(os.sched_getaffinity(0))
    if count > len(allowed):
        raise RuntimeError(f"Requested {count} CPUs, only {len(allowed)} allowed")
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        with sock.makefile("rwb") as stream:
            greeting = json.loads(stream.readline())
            if "QMP" not in greeting:
                raise RuntimeError("Missing QMP greeting")
            qmp_command(stream, "qmp_capabilities")
            vcpus = sorted(qmp_command(stream, "query-cpus-fast"),
                           key=lambda cpu: cpu["cpu-index"])
            if len(vcpus) != count:
                raise RuntimeError(f"Expected {count} vCPUs, QMP reports {len(vcpus)}")
            mapping = []
            for vcpu, host_cpu in zip(vcpus, allowed):
                tid = vcpu["thread-id"]
                os.sched_setaffinity(tid, {host_cpu})
                mapping.append({"vcpu": vcpu["cpu-index"], "tid": tid,
                                "host_cpu": host_cpu})
            return mapping


def provenance(cwd):
    def git(*args):
        result = subprocess.run(["git", "-C", str(cwd), *args],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return result.stdout if result.returncode == 0 else b""

    tree_digest = hashlib.sha256()
    paths = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", ".")
    for name in sorted(set(paths.split(b"\0")) - {b""}):
        path = cwd / os.fsdecode(name)
        if not path.exists() and not path.is_symlink():
            continue
        tree_digest.update(name + b"\0")
        tree_digest.update(str(path.lstat().st_mode).encode() + b"\0")
        if path.is_symlink():
            tree_digest.update(os.fsencode(os.readlink(path)))
        elif path.is_file():
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            tree_digest.update(digest.digest())
        tree_digest.update(b"\0")
    return {"commit": git("rev-parse", "HEAD").decode().strip(),
            "status": git("status", "--porcelain").decode(),
            "tracked_diff_sha256": hashlib.sha256(git("diff", "HEAD", "--binary")).hexdigest(),
            "source_tree_sha256": tree_digest.hexdigest(),
            "source_tree_scope": "cwd tracked and nonignored untracked files; excludes generated ignored outputs",
            "host": list(os.uname()), "allowed_cpus": sorted(os.sched_getaffinity(0))}


def terminate_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)


def artifact_hashes(paths):
    results = []
    for path in paths:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        results.append({"path": str(path.resolve()), "bytes": path.stat().st_size,
                        "sha256": digest.hexdigest()})
    return results


def owned_topology(args,proc,owner):
    owned.verify_qemu(owner)
    with socket.create_connection(('127.0.0.1',args.qmp_port),timeout=10)as sock,sock.makefile('rwb')as stream:
        greeting=json.loads(stream.readline());qmp_command(stream,'qmp_capabilities')
        kvm=qmp_command(stream,'query-kvm');cpus=sorted(qmp_command(stream,'query-cpus-fast'),key=lambda x:x['cpu-index'])
        memory=qmp_command(stream,'query-memory-size-summary')
    if not kvm.get('enabled') or len(cpus)!=args.cpus or {x['cpu-index']for x in cpus}!=set(range(args.cpus)):
        raise ValueError('Owned RSS realized KVM/vCPU configuration differs')
    if memory!={'base-memory':args.expected_memory_gib*1024**3,'plugged-memory':0}:
        raise ValueError('Owned RSS realized memory differs')
    if any(not(Path('/proc')/str(proc.pid)/'task'/str(cpu['thread-id'])).is_dir()for cpu in cpus):
        raise ValueError('QMP TIDs belong to a different VM; refuse pinning')
    allowed=sorted(os.sched_getaffinity(0))
    if len(allowed)<args.cpus:raise ValueError('Insufficient host CPUs')
    mapping=[]
    for cpu,host in zip(cpus,allowed):
        os.sched_setaffinity(cpu['thread-id'],[host]);actual=sorted(os.sched_getaffinity(cpu['thread-id']))
        if actual!=[host]:raise ValueError('Owned RSS vCPU pinning failed')
        mapping.append(dict(vcpu=cpu['cpu-index'],tid=cpu['thread-id'],host_cpu=host,verified_affinity=actual))
    return dict(greeting=greeting,kvm=kvm,memory=memory,vcpus=cpus,cpu_mapping=mapping)


def run(args):
    args.output=args.output.resolve();args.output.mkdir(parents=True, exist_ok=True)
    log_path = args.output / "serial.log"
    manifest_path = args.output / "result.json"
    if any(args.output.iterdir()):
        raise RuntimeError("Output directory already contains a run; choose a new directory")
    root_owner=owned.read(args.root_owner_receipt)
    runtime=owned.identity(os.getpid());chain=owned.ancestry(os.getpid());owned.validate_lineage(root_owner,chain)
    owned.save(args.output/'runtime-owner.json',dict(kind='owned_linux_rss_vm_runtime',identity=runtime,
               root_runtime=root_owner,lineage=chain,parent_death_signal='SIGKILL'))
    token = "CORTEN_RESULT_" + uuid.uuid4().hex
    marker = re.compile(rb"(?:^|[\r\n])" + token.encode() + rb":([0-9]+)\r*\n")
    prompt = re.compile(args.prompt.encode())
    record = {"schema_version": 1, "started_unix": time.time(),
              "launch": args.launch, "cwd": str(args.cwd),
              "guest_command": args.command, "status": "starting",
              "provenance": provenance(args.cwd),
              "boot_timeout_seconds": args.boot_timeout,
              "workload_timeout_seconds": args.timeout,"kind":"owned_linux_rss_vm_trial",
              "root_runtime":root_owner,"runtime_owner":owned.item(args.output/'runtime-owner.json'),
              "expected_memory_gib":args.expected_memory_gib,"qemu":owned.item(args.expected_qemu)}
    from rss_execution_context import capture
    record['execution_context']=capture(args.runtime_context)
    master, slave = pty.openpty()
    proc = None
    tail = b""
    sent = False
    workload_start = None
    start = time.monotonic()
    deadline = start + args.boot_timeout
    try:
        with log_path.open("xb") as log, selectors.DefaultSelector() as selector:
            proc = subprocess.Popen(args.launch, cwd=args.cwd, stdin=slave,
                                    stdout=slave, stderr=slave, start_new_session=True,preexec_fn=owned.child_guard(os.getpid()))
            owner=owned.capture_launch(proc,args.expected_qemu,root_owner,runtime)
            owned.save(args.output/"launch-owner.json",owner)
            record["launch_owner"]=owned.item(args.output/"launch-owner.json")
            os.close(slave)
            slave = None
            selector.register(master, selectors.EVENT_READ)
            while True:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Workload timed out" if sent else "Build/boot timed out")
                ready = selector.select(timeout=min(1, max(0, deadline - time.monotonic())))
                if not ready:
                    if proc.poll() is not None:
                        raise RuntimeError(f"VM exited before result marker (exit {proc.returncode})")
                    continue
                try:
                    chunk = os.read(master, 65536)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    chunk = b""
                if not chunk:
                    raise RuntimeError("Serial console closed before result marker")
                log.write(chunk)
                log.flush()
                if not args.quiet:
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                tail = (tail + chunk)[-131072:]
                if not sent and prompt.search(tail):
                    if args.qmp_port:
                        record['qmp']=owned_topology(args,proc,owner)
                        record['cpu_mapping']=record['qmp']['cpu_mapping']
                        record['ownership_verified_before_workload']=True
                        record['qemu_argv']=(Path('/proc')/str(proc.pid)/'cmdline').read_bytes().rstrip(b'\0').decode().split('\0')
                    # Build outputs now exist. Hash before starting the measured command.
                    record["artifacts"] = artifact_hashes(args.artifact)
                    record["boot_seconds"] = time.monotonic() - start
                    record["workload_started_unix"] = time.time()
                    workload_start = time.monotonic()
                    # The random marker must be an output line, never the echoed input.
                    shell = f"( {args.command}\n); corten_status=$?; printf '\\n{token}:%s\\n' \"$corten_status\"\n"
                    os.write(master, shell.encode())
                    sent = True
                    tail = b""
                    deadline = time.monotonic() + args.timeout
                elif sent and (match := marker.search(tail)):
                    record["guest_exit_code"] = int(match.group(1))
                    record["workload_wall_seconds"] = time.monotonic() - workload_start
                    record["status"] = "passed" if record["guest_exit_code"] == 0 else "failed"
                    if args.shutdown:
                        os.write(master, (args.shutdown + "\n").encode())
                        try:
                            proc.wait(timeout=args.shutdown_timeout)
                        except subprocess.TimeoutExpired:
                            record["forced_shutdown"] = True
                    break
    except (Exception, KeyboardInterrupt) as exc:
        record["status"] = "error"
        record["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if proc is not None:
            try:
                terminate_group(proc)
            except Exception as error:
                record['status']='error';record['cleanup_error']=str(error)
                if (args.output/'launch-owner.json').exists():
                    owned.signal_identity(owned.read(args.output/'launch-owner.json')['identity'],signal.SIGKILL)
                    proc.wait(timeout=10)
            record["launcher_exit_code"] = proc.returncode
        os.close(master)
        if slave is not None:
            os.close(slave)
        record["elapsed_seconds"] = time.monotonic() - start
        record['ended_unix']=time.time()
        if log_path.exists():
            with log_path.open("rb") as stream:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
                record["serial_sha256"] = digest.hexdigest()
        manifest_path.write_text(json.dumps(record, indent=2) + "\n")
    print(f"{record['status']}: {manifest_path}", file=sys.stderr)
    return 0 if record["status"] == "passed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument("--command", required=True, help="Command evaluated by the guest shell")
    parser.add_argument("--prompt", default=r"(?:^|[\r\n])[^\r\n]*[~/#] # ?$",
                        help="Regex for the guest shell prompt")
    parser.add_argument("--boot-timeout", type=float, default=1800)
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--shutdown", default="exit")
    parser.add_argument("--shutdown-timeout", type=float, default=20)
    parser.add_argument("--qmp-port", type=int)
    parser.add_argument("--cpus", type=int)
    parser.add_argument("--artifact", type=Path, action="append", default=[],
                        help="Kernel/initramfs artifact to hash once the guest boots; repeatable")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument('--expected-qemu',type=Path,required=True)
    parser.add_argument('--expected-memory-gib',type=int,required=True)
    parser.add_argument('--root-owner-receipt',type=Path,required=True)
    parser.add_argument('--runtime-context',type=Path,required=True)
    parser.add_argument("launch", nargs=argparse.REMAINDER, help="Launcher argv following --")
    args = parser.parse_args()
    if args.launch and args.launch[0] == "--":
        args.launch.pop(0)
    if not args.launch:
        parser.error("Provide a VM launch command after --")
    if not args.qmp_port or args.expected_memory_gib<1:
        parser.error("Owned RSS VM requires QMP and positive memory")
    if args.qmp_port and (args.cpus is None or args.cpus < 1):
        parser.error("--qmp-port requires --cpus with a positive count")
    if min(args.timeout, args.boot_timeout, args.shutdown_timeout) <= 0:
        parser.error("Timeouts must be positive")
    return run(args)


def interrupt_on_termination(signum, frame):
    # Preserve the result manifest and terminate the separately owned launcher
    # session through run()'s finally block. Repeated TERM must not abort cleanup.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt("terminated by SIGTERM")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt_on_termination)
    sys.exit(main())
