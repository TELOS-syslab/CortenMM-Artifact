#!/usr/bin/env python3
"""Run repeated x86 workloads with immutable plans and failure-preserving resume."""

import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
PARSEC_PAPER_APPS = ["canneal", "dedup", "streamcluster", "blackscholes", "bodytrack",
                     "facesim", "fluidanimate", "freqmine", "vips", "swaptions"]
PARSEC_ALL_APPS = PARSEC_PAPER_APPS + ["ferret", "x264"]
DEFAULTS = dict(systems=["linux", "corten-rw", "corten-adv"],
                families=["micro", "jvm", "metis", "dedup", "psearchy", "parsec", "lmbench"],
                threads="1 2 4 8 16 32 64 128 192 256 320 384", parsec_threads="1 8",
                parsec_apps=PARSEC_PAPER_APPS, repeats=5, no_ablations=False,
                only_ablation=None)
SCOPE = "x86 micro, JVM, Metis, dedup, psearchy, PARSEC, LMbench, macro adv-DVA/base ablations unless disabled; memory/RSS, RadixVM/NrOS, and RISC-V need separate collectors; PARSEC defaults to ten plotted applications, ferret/x264 require --parsec-apps"


class MatrixError(Exception):
    pass


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def file_hash(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def save_json(path, value, exclusive=False):
    text = json.dumps(value, indent=2) + "\n"
    if exclusive:
        with path.open("x") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
    else:
        temporary = path.with_suffix(".tmp")
        with temporary.open("w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)


@contextmanager
def lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MatrixError(f"Another matrix runner holds {path}") from None
        # Never unlink a flock file: waiters could otherwise lock different inodes.
        yield stream.fileno()


def identity(path, cache=None):
    """Bind input bytes, independently of OSDK's internal hard-link lifetime.

    Bundle regeneration may remove/recreate a link without changing the input.
    Rehash once per resolved path on every plan/resume invocation; never use
    timestamps as a persistent content cache.
    """
    path = path.resolve()
    cache = {} if cache is None else cache
    key = str(path)
    if key in cache:
        return dict(cache[key])
    try:
        before = path.stat()
    except OSError as exc:
        return dict(path=str(path.absolute()), unavailable_errno=exc.errno)
    value = dict(path=key, size=before.st_size, sha256=file_hash(path))
    after = path.stat()
    signature = lambda stat: (stat.st_dev, stat.st_ino, stat.st_size,
                              stat.st_mtime_ns, stat.st_ctime_ns)
    if signature(before) != signature(after):
        raise MatrixError("Input changed while hashing: " + key)
    cache[key] = value
    return dict(value)


def source_files(root, systems):
    # Deliberately omit generated targets, data disks, profiling output and docs.
    roots = ["scripts/step_by_step_scripts", "scripts/evaluation/run_matrix.py",
             "scripts/evaluation/run_vm.py", "scripts/evaluation/prebuilt_corten.py", "scripts/container_run_all_experiments.sh",
             "scripts/host_run_all_experiments.sh", "environment"]
    kernel_dirs = [f"cortenmm-{system[7:]}" for system in systems if system.startswith("corten-")]

    def listed(directory, pathspecs):
        proc = subprocess.run(["git", "-C", str(directory), "ls-files", "-z", "--cached",
                               "--others", "--exclude-standard", "--", *pathspecs],
                              check=True, stdout=subprocess.PIPE)
        return {Path(os.fsdecode(entry)) for entry in proc.stdout.split(b"\0") if entry}

    names = listed(root, roots + kernel_dirs)
    for name in kernel_dirs:
        prefix = Path(name)
        tree = root / prefix
        if (tree / ".git").exists():
            names.discard(prefix)
            names.update(prefix / entry for entry in listed(tree, ["."]))
        elif prefix in names:
            raise MatrixError(f"Initialize {name} with git submodule update --init")
    extensions = {".rs", ".toml", ".lock", ".sh", ".py", ".c", ".h", ".S", ".ld",
                  ".template", ".nix", ".json", ".cfg", ".config", ".patch", ".s", ".lds", ".inc", ".mk", ".conf"}
    excluded = {"target", "build", "output", "outputs", "corten_outputs", "__pycache__", ".git"}
    files = []
    for name in sorted(names):
        path = root / name
        if excluded.intersection(path.relative_to(root).parts):
            continue
        if name.parts[0] == "environment" and path.suffix == ".json" and not (
                path.name.endswith(".lock.json") or path.name == "build-result.json"):
            continue
        if path.suffix not in extensions and path.name not in {
                "Makefile", "Dockerfile", "VERSION", "DOCKER_IMAGE_VERSION"}:
            continue
        if path.is_file() or path.is_symlink():
            files.append(path)
    return files


def provenance(root, systems):
    paths = source_files(root, systems)
    source = {str(p.relative_to(root)): {"sha256": file_hash(p), "mode": p.stat().st_mode,
                                       "link": os.readlink(p) if p.is_symlink() else None}
              for p in paths}
    # Freeze actual bytes. OSDK may recreate hard links during normal runs.
    # run_vm additionally records actual booted artifact SHA-256 values.
    inputs = {"ARTIFACT_INITRAMFS": root / "cortenmm-adv/test/initramfs/build/artifact-initramfs.cpio.gz",
              "BENCH_DATA_IMAGE": root / "cortenmm-adv/test/build/bench_data.img",
              "QEMU": Path("/usr/local/qemu/bin/qemu-system-x86_64")}
    if "linux" in systems:
        inputs["LINUX_KERNEL"] = Path("/root/linux-6.13.8/bzImage")
    ignored_env = {"CORTEN_RESULTS_DIR", "CORTEN_THREAD_COUNTS", "CORTEN_SYSTEM_LABEL"}
    environment = {k: v for k, v in sorted(os.environ.items())
                   if k not in ignored_env and (k.startswith(("CORTEN_", "BENCH_", "LINUX_", "CARGO_", "RUST", "NIX_"))
                       or k in {"ARTIFACT_INITRAMFS", "ARTIFACT_EXT2_IMAGE", "ARTIFACT_EXFAT_IMAGE", "QEMU", "QMP_PORT", "PATH", "LD_LIBRARY_PATH",
                                "MAKEFLAGS", "MAKEOVERRIDES", "CC", "CXX", "AR", "BASH_ENV"})}
    if os.environ.get("BENCH_RUN_DIR") or os.environ.get("BENCH_RESULTS_IMAGE"):
        raise MatrixError("BENCH_RUN_DIR and BENCH_RESULTS_IMAGE are incompatible with isolated matrix attempts")
    commit = subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()
    prebuilt = None
    input_cache = {}
    if os.environ.get("CORTEN_PREBUILT_MANIFEST"):
        prebuilt_path = Path(os.environ["CORTEN_PREBUILT_MANIFEST"]).resolve()
        prebuilt_manifest = json.loads(prebuilt_path.read_text())
        if prebuilt_manifest.get("kind") != "retained_ordinary_corten_builds":
            raise MatrixError("Unsupported prebuilt manifest")
        prebuilt = dict(path=str(prebuilt_path), sha256=file_hash(prebuilt_path), manifest=prebuilt_manifest)
        prebuilt["bound_input_metadata"] = {
            item["path"]: identity(Path(item["path"]), input_cache)
            for system in systems if system.startswith("corten-")
            for item in [prebuilt_manifest["variants"][system]["receipt"],
                         *prebuilt_manifest["variants"][system]["artifacts"],
                         *prebuilt_manifest["variants"][system]["build_evidence"],
                         *prebuilt_manifest["runtime_inputs"].values()]}
    input_records = {key: identity(Path(os.environ.get(key, str(path))), input_cache) for key, path in inputs.items()}
    for system in systems:
        if system.startswith("corten-"):
            variant = system.removeprefix("corten-")
            for variable, filename in (("ARTIFACT_EXT2_IMAGE", "ext2.img"),
                                       ("ARTIFACT_EXFAT_IMAGE", "exfat.img"),
                                       ("BENCH_DATA_IMAGE", "bench_data.img")):
                path = Path(os.environ.get(variable, str(root / f"cortenmm-{variant}/test/build" / filename)))
                input_records[f"{system}:{variable}"] = identity(path, input_cache)
    build_result = root / "environment/build-result.json"
    if build_result.exists():
        pinned = json.loads(build_result.read_text())
        for key, field in [("ARTIFACT_INITRAMFS", "guest_archive"), ("BENCH_DATA_IMAGE", "benchmark_disk")]:
            if pinned.get(field) and pinned.get(field + "_sha256") and (
                    str((root / pinned[field]).resolve()) == input_records[key]["path"]):
                input_records[key]["expected_sha256"] = pinned[field + "_sha256"]
                input_records[key]["sha256_source"] = "environment/build-result.json (not rehashed by matrix)"
    return {"root": str(root), "commit": commit, "prebuilt_corten": prebuilt, "source": source, "environment": environment,
            "inputs": input_records,
            "host": {k: getattr(os.uname(), k) for k in ("sysname", "release", "version", "machine")},
            "allowed_cpus": sorted(os.sched_getaffinity(0)),
            "python": sys.version,
            "source_scope": "Git-listed nonignored source/build files in selected kernel trees, wrappers, VM/matrix runners and environment; excludes generated outputs and documentation",
            "input_identity_policy": "resolved path, size and SHA-256 freshly rehashed at plan/resume, once per unique input path; per-VM boot artifact SHA-256 in result.json; hard-link ctime is not content identity"}


def make_entries(args, root):
    scripts = root / "scripts/step_by_step_scripts"
    names = {"micro": "microbench", "jvm": "macrojvm", "metis": "macrometis",
             "dedup": "macrodedup", "psearchy": "macropsearchy", "parsec": "allparsec", "lmbench": "lmbench"}
    plan = []
    for repeat in range(args.repeats):
        # Rotate system order to reduce systematic warmup/drift bias.
        shift = repeat % len(args.systems)
        systems = args.systems[shift:] + args.systems[:shift]
        for family in args.families:
            if args.only_ablation:
                label, flags = {
                    "dva": ("corten-adv-dva", "BENCH_FEATURES=artifact_busy_poll FEATURES="),
                    "base": ("corten-base", "BENCH_FEATURES=artifact_busy_poll FEATURES=single_vmar_alloc"),
                }[args.only_ablation]
                argv = ["bash", str(scripts / (names[family] + ".sh")), "corten-adv"]
                allocator = "pt" if family in ["dedup", "psearchy"] else None
                if allocator:
                    argv.append(allocator)
                plan.append({"repeat": repeat + 1, "family": family, "system": label,
                             "allocator": allocator, "argv": argv, "threads": args.threads,
                             "make_args": flags, "status": "planned"})
                continue
            for system in systems:
                allocators = ["pt", "tc"] if family in ["dedup", "psearchy"] and system != "corten-rw" else ["pt"] if family in ["dedup", "psearchy"] else [None]
                for allocator in allocators:
                    argv = ["bash", str(scripts / (names[family] + ".sh")), system]
                    if allocator:
                        argv.append(allocator)
                    plan.append({"repeat": repeat + 1, "family": family, "system": system,
                                 "allocator": allocator, "argv": argv,
                                 "threads": args.parsec_threads if family == "parsec" else args.threads,
                                 "status": "planned"})
            if not args.no_ablations and "corten-adv" in systems and family in ["jvm", "metis", "dedup", "psearchy"]:
                for label, flags in [("corten-adv-dva", "BENCH_FEATURES=artifact_busy_poll"),
                                     ("corten-base", "BENCH_FEATURES=artifact_busy_poll FEATURES=single_vmar_alloc")]:
                    argv = ["bash", str(scripts / (names[family] + ".sh")), "corten-adv"]
                    allocator = "pt" if family in ["dedup", "psearchy"] else None
                    if allocator:
                        argv.append(allocator)
                    plan.append({"repeat": repeat + 1, "family": family, "system": label,
                                 "allocator": allocator, "argv": argv, "threads": args.threads,
                                 "make_args": flags, "status": "planned"})
    for index, entry in enumerate(plan, 1):
        entry.pop("status")
        entry["id"] = f"trial-{index:04d}-{entry['family']}-{entry['system']}"
        if entry["family"] == "parsec":
            entry["parsec_apps"] = list(args.parsec_apps)
        entry["expected_guests"] = (3 if entry["family"] == "lmbench" else
                                    len(entry["threads"].split()) * {"micro": 10, "parsec": len(args.parsec_apps)}.get(entry["family"], 1))
    return plan


def evidence(directory):
    return {str(path.relative_to(directory)): file_hash(path)
            for path in sorted(directory.rglob("result.json"))}


def validate_state(record, plan, output):
    if record.get("schema_version") != 2 or record.get("plan_sha256") != digest(plan):
        raise MatrixError("Matrix/plan identity mismatch (legacy matrices cannot resume)")
    entries = record.get("entries", [])
    if len(entries) != len(plan["entries"]):
        raise MatrixError("Matrix entry count differs from immutable plan")
    for entry, expected in zip(entries, plan["entries"]):
        state_keys = {"status", "attempts", "output", "exit_code", "ended_unix"}
        if set(entry) - set(expected) - state_keys or any(entry.get(k) != v for k, v in expected.items()):
            raise MatrixError("Matrix entry differs from immutable plan")
        attempts = entry.get("attempts", [])
        passed = 0
        for number, attempt in enumerate(attempts, 1):
            directory = output / expected["id"] / f"attempt-{number:04d}"
            if attempt.get("number") != number or attempt.get("output") != str(directory):
                raise MatrixError("Invalid/duplicate attempt or output path")
            if attempt.get("status") not in {"running", "passed", "failed", "interrupted"}:
                raise MatrixError("Invalid attempt status")
            if attempt["status"] == "running" and number != len(attempts):
                raise MatrixError("Only the latest attempt may be running")
            if attempt["status"] == "passed":
                passed += 1
                if number != len(attempts) or attempt.get("exit_code") != 0:
                    raise MatrixError("A successful trial cannot have further attempts")
            receipt = directory / "attempt.json"
            if attempt["status"] != "running":
                if not receipt.exists() or json.loads(receipt.read_text()) != attempt:
                    raise MatrixError("Attempt receipt differs from matrix state")
                if evidence(directory) != attempt.get("result_sha256"):
                    raise MatrixError("Retained guest evidence changed")
        if passed > 1:
            raise MatrixError("Duplicate successful trial")
        status = attempts[-1]["status"] if attempts else "planned"
        if entry.get("status") != status:
            raise MatrixError("Entry status differs from attempt ledger")
        expected_output = attempts[-1]["output"] if passed else None
        if entry.get("output") != expected_output:
            raise MatrixError("Only a complete successful attempt may be summarized")
        actual = set((output / expected["id"]).glob("attempt-*"))
        known = {output / expected["id"] / f"attempt-{n:04d}" for n in range(1, len(attempts) + 1)}
        pending_creation = {Path(attempts[-1]["output"])} if status == "running" else set()
        if actual - known or known - actual - pending_creation:
            raise MatrixError("Unrecorded/missing attempt directory; preserve it and audit before proceeding")


def complete_attempt(entry, directory, status, code, error=None):
    attempt = entry["attempts"][-1]
    attempt.update(status=status, exit_code=code, ended_unix=time.time(), result_sha256=evidence(directory))
    if error:
        attempt["error"] = error
    receipt = directory / "attempt.json"
    if receipt.exists():
        # A crash between the receipt and matrix writes must not erase evidence.
        number = 1
        while (directory / f"completion-before-interruption-{number:04d}.json").exists():
            number += 1
        receipt.rename(directory / f"completion-before-interruption-{number:04d}.json")
    save_json(receipt, attempt)
    entry.update(status=status, exit_code=code, ended_unix=attempt["ended_unix"],
                 output=str(directory) if status == "passed" else None)


def check_guest_results(results, entry, plan):
    if len(results) != entry["expected_guests"] or any(
            r.get("status") != "passed" or r.get("guest_exit_code") != 0 for r in results):
        return f"Expected {entry['expected_guests']} successful guests; found {len(results)} result manifests"
    archive = plan["provenance"]["inputs"]["ARTIFACT_INITRAMFS"]
    if archive.get("expected_sha256"):
        for result in results:
            artifacts = {a["path"]: a["sha256"] for a in result.get("artifacts", [])}
            if artifacts.get(archive["path"]) != archive["expected_sha256"]:
                return "Booted guest archive does not match the plan's pinned SHA-256"
    return None


def stop(proc):
    if proc is None:
        return
    try:
        # run_vm owns a separate QEMU session. SIGINT lets its finally block
        # terminate that session; SIGTERM's default action would bypass cleanup.
        os.killpg(proc.pid, signal.SIGINT)
        # Allow run_vm its two 10-second launcher termination/reap windows.
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    except ProcessLookupError:
        pass


def execute(args, root, output, record, plan, lock_fds):
    manifest = output / "matrix.json"
    if args.dry_run:
        print(f"Planned {len(record['entries'])} workload-script invocations: {manifest}")
        return 0
    record["dry_run"] = False
    # Checkpoints are invocation state, never experiment configuration.
    if record.pop("checkpoint", None) is not None:
        save_json(manifest, record)
    executed = 0
    for index, entry in enumerate(record["entries"], 1):
        if entry["status"] == "passed":
            continue
        if entry["status"] != "planned" and not args.retry_failed:
            continue
        # Checks happen outside the timed guest. Source/build/input mutation
        # requires a fresh plan, including mutation during an earlier attempt.
        if provenance(root, args.systems) != plan["provenance"]:
            raise MatrixError("Source, configuration, host, or input changed; create a fresh plan")
        if entry["status"] == "running":
            directory = Path(entry["attempts"][-1]["output"])
            directory.mkdir(parents=True, exist_ok=True)
            complete_attempt(entry, directory, "interrupted", None, "Runner stopped before finalizing this attempt")
            save_json(manifest, record)
        directory = output / entry["id"] / f"attempt-{len(entry['attempts']) + 1:04d}"
        attempt = dict(number=len(entry["attempts"]) + 1, status="running",
                       output=str(directory), started_unix=time.time(), context={"hostname": os.uname().nodename, "pid": os.getpid()})
        entry["attempts"].append(attempt)
        entry.update(status="running", output=None)
        save_json(manifest, record)
        directory.mkdir(parents=True, exist_ok=False)
        env = dict(os.environ, CORTEN_RESULTS_DIR=str(directory), CORTEN_THREAD_COUNTS=entry["threads"],
                   CORTEN_SYSTEM_LABEL=entry["system"])
        if entry["family"] == "parsec":
            env["CORTEN_PARSEC_BENCHES"] = " ".join(entry["parsec_apps"])
        if "make_args" in entry:
            env["CORTEN_RUN_ARGS"] = entry["make_args"]
        print(f"[{index}/{len(record['entries'])}, attempt {attempt['number']}] {' '.join(entry['argv'])}", flush=True)
        proc = None
        try:
            with (directory / "driver.log").open("xb") as log:
                proc = subprocess.Popen(entry["argv"], cwd=root, env=env, stdout=log,
                                        stderr=subprocess.STDOUT, start_new_session=True, pass_fds=tuple(lock_fds))
                code = proc.wait()
            results = [json.loads(path.read_text()) for path in directory.rglob("result.json")]
            error = None
            if code == 0:
                error = check_guest_results(results, entry, plan)
                if error:
                    code = 1
            if provenance(root, args.systems) != plan["provenance"]:
                error = "Provenance changed during attempt; create a fresh plan"
                code = 1
            complete_attempt(entry, directory, "passed" if code == 0 else "failed", code, error)
        except BaseException as exc:
            stop(proc)
            complete_attempt(entry, directory, "interrupted" if isinstance(exc, KeyboardInterrupt) else "failed",
                             None, str(exc) or type(exc).__name__)
            save_json(manifest, record)
            raise
        save_json(manifest, record)
        executed += 1
        if code and not args.keep_going:
            return 1
        if args.max_entries is not None and executed >= args.max_entries:
            remaining = [e for e in record["entries"] if e["status"] != "passed"]
            if remaining:
                counts = {status: sum(e["status"] == status for e in remaining)
                          for status in ("planned", "failed", "interrupted", "running")}
                record["checkpoint"] = dict(reason="max_entries", recorded_unix=time.time(),
                                            executed_entries=executed, remaining=len(remaining),
                                            remaining_status_counts=counts, matrix_complete=False)
                save_json(manifest, record)
                print(f"CHECKPOINT: executed {executed} script entries; matrix incomplete "
                      f"({len(remaining)} entries outstanding: {counts}). Resume to continue.", flush=True)
                # Outstanding failures retain precedence over a clean checkpoint.
                return 1 if any(e["status"] != "planned" for e in remaining) else 3
    return int(any(entry["status"] != "passed" for entry in record["entries"]))


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--systems", nargs="+", choices=DEFAULTS["systems"])
    parser.add_argument("--families", nargs="+", choices=DEFAULTS["families"])
    parser.add_argument("--threads")
    parser.add_argument("--parsec-threads")
    parser.add_argument("--parsec-apps", nargs="+", choices=PARSEC_ALL_APPS,
                        help="Explicit PARSEC app selection; default is the ten apps plotted in the paper")
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--no-ablations", action="store_true", default=None)
    parser.add_argument("--only-ablation", choices=("dva", "base"),
                        help="Run one fixed ADV ablation in a separate source/build tree; requires --systems corten-adv and application families")
    parser.add_argument("--dry-run", "--plan-only", action="store_true", help="Write/inspect the plan without executing workloads")
    parser.add_argument("--resume", action="store_true", help="Use an existing plan; omitted options are inherited")
    parser.add_argument("--retry-failed", action="store_true", help="With --resume, retry failed/interrupted script entries in fresh attempts")
    parser.add_argument("--keep-going", action="store_true")
    parser.add_argument("--max-entries", type=int,
                        help="Stop after N newly executed whole script entries; exit 3 at a clean incomplete checkpoint (not immutable plan configuration)")
    args = parser.parse_args(argv)
    output = args.output.resolve()
    try:
        if args.retry_failed and not args.resume:
            raise MatrixError("--retry-failed requires --resume")
        if args.max_entries is not None and args.max_entries < 1:
            raise MatrixError("--max-entries must be positive")
        with ExitStack() as stack:
            # Repository-wide lock also protects different output directories.
            global_fd = stack.enter_context(lock(root / "experiment_outputs/.primary-matrix.lock"))
            output_fd = stack.enter_context(lock(output / ".matrix.lock"))
            plan_path, manifest = output / "plan.json", output / "matrix.json"
            saved = json.loads(plan_path.read_text()) if args.resume else None
            for key, default in DEFAULTS.items():
                value = getattr(args, key)
                if value is None:
                    value = saved["config"].get(key, default) if saved else default
                if key in {"threads", "parsec_threads"}:
                    if not value.split() or any(not n.isdecimal() or int(n) < 1 for n in value.split()):
                        raise MatrixError("Thread lists must contain positive integers")
                    values = [str(int(n)) for n in value.split()]
                    if len(set(values)) != len(values):
                        raise MatrixError("Duplicate thread counts are not independent repeats")
                    value = " ".join(values)
                if key in {"systems", "families", "parsec_apps"} and len(set(value)) != len(value):
                    raise MatrixError(f"Duplicate {key} are not independent repeats")
                setattr(args, key, value)
            if args.only_ablation:
                if args.systems != ["corten-adv"] or not set(args.families) <= {"jvm", "metis", "dedup", "psearchy"}:
                    raise MatrixError("--only-ablation requires --systems corten-adv and only jvm/metis/dedup/psearchy")
                if args.no_ablations or os.environ.get("CORTEN_RUN_ARGS") or os.environ.get("CORTEN_PREBUILT_MANIFEST"):
                    raise MatrixError("Fixed ablation cannot combine --no-ablations, external make flags or prebuilt ordinary products")
            if os.environ.get("CORTEN_PREBUILT_MANIFEST") and any(s.startswith("corten-") for s in args.systems):
                if not args.no_ablations:
                    raise MatrixError("Prebuilt ordinary kernels require --no-ablations; feature overrides need separate bound products")
                if os.environ.get("CORTEN_RUN_ARGS") or os.environ.get("BENCH_RESULTS_IMAGE"):
                    raise MatrixError("Prebuilt ordinary kernels cannot apply make feature or result-disk overrides")
            if args.repeats < 1:
                raise MatrixError("--repeats must be positive")
            plan = dict(schema_version=2, config={k: getattr(args, k) for k in DEFAULTS},
                        entries=make_entries(args, root), provenance=provenance(root, args.systems))
            if args.resume:
                if saved != plan:
                    raise MatrixError("Configuration/script/source/provenance differs from immutable plan; use a fresh output directory")
                record = json.loads(manifest.read_text())
                validate_state(record, plan, output)
            else:
                if plan_path.exists() or manifest.exists() or list(output.glob("trial-*")):
                    raise MatrixError("Output already contains a plan or trials; use --resume or a fresh directory")
                save_json(plan_path, plan, exclusive=True)
                record = dict(schema_version=2, plan_sha256=digest(plan), started_unix=time.time(),
                              dry_run=args.dry_run, scope=SCOPE,
                              entries=[dict(entry, status="planned", attempts=[], output=None) for entry in plan["entries"]])
                save_json(manifest, record)
            return execute(args, root, output, record, plan, (global_fd, output_fd))
    except (MatrixError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"matrix: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


def interrupt_on_termination(signum, frame):
    # Repeated TERM must not interrupt stop() or the interrupted-attempt write.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt("terminated by SIGTERM")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt_on_termination)
    raise SystemExit(main())
