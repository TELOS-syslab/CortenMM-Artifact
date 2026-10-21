#!/usr/bin/env python3
"""Create and resume immutable, serial RadixVM trial plans (no implicit retries)."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from run_radixvm import guest_command

THREADS = [1, 2, 4, 8, 16, 32, 64, 128, 192, 256, 320, 384]
RUNNER = Path(__file__).with_name("run_radixvm.py").resolve()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def profiles(kind):
    if kind == "metis":
        return [("metis", "low", "unfixed")]
    if kind == "fixed-low-diagnostic":
        return [(op, "low", "fixed") for op in ("mmap", "mmap_pf")]
    return [(op, contention, "fixed" if contention == "high" else "unfixed")
            for op in ("mmap", "mmap_pf", "pf", "munmap_virt", "munmap")
            for contention in ("low", "high")]


def create(a):
    if a.repetitions < 1 or a.cpus < 1 or a.timeout <= 0 or a.boot_timeout <= 0:
        raise ValueError("Positive repetitions, CPUs and timeouts required")
    kernel = a.kernel.resolve(strict=True)
    staging = json.loads((kernel.parent.parent / "staging.json").read_text())
    max_cpus = staging["max_cpus"]
    if a.cpus > max_cpus:
        raise ValueError("Guest CPUs exceed staged kernel maximum")
    if a.kind == "metis" and max_cpus != 128:
        raise ValueError("Metis requires the separate max-128 staged build")
    threads = a.threads or [n for n in THREADS if n <= a.cpus]
    if any(n < 1 or n > a.cpus for n in threads) or len(set(threads)) != len(threads):
        raise ValueError("Require unique worker counts within guest CPU count")
    a.output.mkdir(parents=True, exist_ok=False)
    artifacts = [kernel, RUNNER, Path(__file__).resolve(), RUNNER.parent.parent / "run_vm.py"]
    artifacts += [kernel.parent.parent / name for name in ("staging.json", "staging.patch", "build.json")]
    plan = {"schema_version": 1, "created_unix": time.time(), "kind": a.kind,
            "repetitions": a.repetitions, "cpus": a.cpus, "memory": a.memory,
            "cpu_model": a.cpu_model, "timebase_calibrated": False,
            "status_semantics": "all attempts retained; failed attempts never converted to zero or silently retried",
            "artifacts": {str(path): digest(path) for path in artifacts}, "trials": []}
    for repetition in range(1, a.repetitions + 1):
        for n in threads:
            for op, contention, mapping in profiles(a.kind):
                trial_id = f"r{repetition:02}-{op}-{mapping}-{contention}-n{n:03}"
                output = a.output.resolve() / trial_id
                argv = [sys.executable, str(RUNNER), "--kernel", str(kernel), "--output", str(output),
                        "--workload", op, "--threads", str(n), "--cpus", str(a.cpus),
                        "--memory", a.memory, "--contention", contention, "--mapping", mapping,
                        "--cpu-model", a.cpu_model, "--qmp-port", str(a.qmp_port),
                        "--timeout", str(a.timeout), "--boot-timeout", str(a.boot_timeout)]
                plan["trials"].append({"id": trial_id, "repetition": repetition,
                                       "workload": op, "threads": n, "contention": contention,
                                       "mapping": mapping, "output": str(output), "argv": argv,
                                       "guest_command": guest_command(op, n, contention, mapping)})
    (a.output / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    print(f"Prepared {len(plan['trials'])} independent trials: {a.output / 'plan.json'}")


def run(a):
    plan = json.loads(a.plan.read_text())
    for name, expected in plan["artifacts"].items():
        if digest(name) != expected:
            raise ValueError("Plan artifact changed: " + name)
    started, launched = time.monotonic(), 0
    for trial in plan["trials"]:
        output = Path(trial["output"])
        result = output / "result.json"
        if result.exists():
            record = json.loads(result.read_text())
            if record["status"] not in ("passed", "error"):
                raise ValueError("Nonterminal result requires audit: " + str(result))
            continue
        if output.exists():
            raise ValueError("Interrupted attempt requires audit; preserve directory and use a new plan: " + str(output))
        if a.max_trials is not None and launched >= a.max_trials:
            break
        if a.max_seconds is not None and time.monotonic() - started >= a.max_seconds:
            break
        print("Launching", trial["id"], flush=True)
        completed = subprocess.run(trial["argv"])
        launched += 1
        if not result.exists():
            raise RuntimeError(f"Runner exited {completed.returncode} without result: {trial['id']}")
        if completed.returncode and a.stop_on_error:
            break
    summary = {"plan_sha256": digest(a.plan), "updated_unix": time.time(), "total": len(plan["trials"]),
               "passed": [], "error": [], "unrun": []}
    for trial in plan["trials"]:
        result = Path(trial["output"]) / "result.json"
        status = json.loads(result.read_text())["status"] if result.exists() else "unrun"
        summary[status].append(trial["id"])
    (a.plan.parent / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps({name: len(summary[name]) for name in ("passed", "error", "unrun")}))
    return 1 if summary["error"] else 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="action", required=True)
    c = commands.add_parser("create")
    c.add_argument("--output", type=Path, required=True)
    c.add_argument("--kernel", type=Path, required=True)
    c.add_argument("--kind", choices=["paper-micro", "fixed-low-diagnostic", "metis"], required=True)
    c.add_argument("--cpus", type=int, required=True)
    c.add_argument("--threads", type=int, nargs="+")
    c.add_argument("--repetitions", type=int, default=5)
    c.add_argument("--memory", default="240G")
    c.add_argument("--cpu-model", default="default")
    c.add_argument("--qmp-port", type=int, default=31363)
    c.add_argument("--timeout", type=float, default=600)
    c.add_argument("--boot-timeout", type=float, default=300)
    r = commands.add_parser("run")
    r.add_argument("plan", type=Path)
    r.add_argument("--max-trials", type=int)
    r.add_argument("--max-seconds", type=float, help="Stop before the next trial after this duration")
    r.add_argument("--stop-on-error", action="store_true")
    a = p.parse_args()
    return create(a) if a.action == "create" else run(a)


if __name__ == "__main__":
    sys.exit(main())
