#!/usr/bin/env python3
"""Summarize successful VM trials without historical clock or plot adjustments."""

import argparse
from collections import defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import random
import re
import statistics


def parse_measurements(text, family):
    """Yield (workload, threads, metric, unit, value); keep every completed result."""
    if family == "lmbench":
        pattern = r"Process (fork\+exit|fork\+execve|fork\+/bin/sh(?: -c)?):\s*(\d+(?:\.\d+)?)\s+microseconds"
        for label, value in re.findall(pattern, text):
            workload = "fork" if label == "fork+exit" else "fork+exec" if label == "fork+execve" else "shell"
            yield workload, 1, "latency", "us", float(value)
        return
    if family == "micro_x86":
        blocks = re.split(r"\*\*\*(.*?)\*\*\*", text)
        for name, body in zip(blocks[1::2], blocks[2::2]):
            threads = re.search(r"<#\)<\+< RESULTS of (\d+) threads >\+>\(#>", body)
            latencies = re.search(r"Avg Lat \(ns\): ([\d\s]+)", body)
            if not threads or not latencies:
                continue
            samples = [int(x) for x in latencies.group(1).split()]
            if len(samples) < 16 or any(x <= 0 for x in samples):
                raise ValueError("Micro trial requires at least 16 positive latency samples")
            count = int(threads.group(1))
            yield name.strip(), count, "throughput", "ops/us", 1000 * count / statistics.mean(samples[-16:])
        return
    blocks = re.findall(r"\*\*\*TEST_START\*\*\*(.*?)\*\*\*TEST_END\*\*\*", text, re.S)
    for body in blocks:
        if family == "jvm":
            match = re.search(r"Using (\d+) threads.*?Time consumed:\s*(\d+)\s*ns", body, re.S)
            if match:
                yield "jvm", int(match[1]), "latency", "ms", float(match[2]) / 1e6
        elif family == "metis":
            match = re.search(r"^\s*(\d+),\s*(\d+)\s*$", body, re.M)
            if match:
                yield "metis", int(match[1]), "throughput", "jobs/min", 60000 / float(match[2])
        elif family in ("dedup", "parsec"):
            match = re.search(r"\[Result Summary\]\s*(\d+),\s*(\d+(?:\.\d+)?)", body)
            app = re.search(r"Running application:\s*(\w+)", body)
            if match and (family == "dedup" or app):
                yield ("dedup" if family == "dedup" else app[1]), int(match[1]), "throughput", "jobs/min", float(match[2]) / 60
        elif family == "psearchy":
            match = re.search(r"^\s*(\d+):.*?total throughput:\s*(\d+(?:\.\d+)?)\s*jobs/hour", body, re.M | re.S)
            if match:
                yield "psearchy", int(match[1]), "throughput", "jobs/min", float(match[2]) / 60


def interval(values):
    """Deterministic percentile bootstrap of the median over independent VM trials."""
    rng = random.Random(0)
    estimates = sorted(statistics.median(rng.choices(values, k=len(values))) for _ in range(5000))
    return [estimates[124], estimates[4874]]


def compare(values, target, metric, minimum):
    median = statistics.median(values)
    result = {"trials": len(values), "median": median,
              "minimum": min(values), "maximum": max(values),
              "median_ci95": interval(values) if len(values) >= minimum else None,
              "paper_target": target, "status": "no_reference"}
    if target is None:
        return result
    quality = (lambda value: target / value) if metric == "latency" else (lambda value: value / target)
    result["quality"] = quality(median)
    if len(values) < minimum:
        result["status"] = "insufficient_trials"
    else:
        low, high = sorted(quality(value) for value in result["median_ci95"])
        result["quality_ci95"] = [low, high]
        result["status"] = "not_worse" if low >= 1 else "regression" if high < 1 else "inconclusive"
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--family", choices=["micro_x86", "jvm", "metis", "dedup", "psearchy", "parsec", "lmbench"], required=True)
    parser.add_argument("--system", required=True, help="Exact paper system key, including allocator suffix if applicable")
    parser.add_argument("--targets", type=Path, default=Path(__file__).resolve().parents[2] / "migration/paper-targets.csv")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--minimum-trials", type=int, default=5)
    parser.add_argument("--purpose", choices=["diagnostic", "evaluation"], default="diagnostic")
    parser.add_argument("runs", nargs="+", type=Path, help="Directories containing result.json and serial.log")
    args = parser.parse_args()
    if args.minimum_trials < 2:
        parser.error("At least two independent trials are required for intervals")
    targets = {}
    with args.targets.open() as stream:
        for row in csv.DictReader(stream):
            if row["family"] == args.family and row["system"] == args.system:
                key = (row["workload"], int(row["threads"]), row["metric"], row["unit"])
                targets[key] = float(row["value"])
    values = defaultdict(list)
    manifests = []
    seen = set()
    for directory in args.runs:
        directory = directory.resolve()
        if directory in seen:
            raise ValueError(f"Duplicate independent-trial directory: {directory}")
        seen.add(directory)
        manifest = json.loads((directory / "result.json").read_text())
        if manifest.get("status") != "passed" or manifest.get("guest_exit_code") != 0:
            raise ValueError(f"Cannot summarize unsuccessful run {directory}")
        raw = (directory / "serial.log").read_bytes()
        if hashlib.sha256(raw).hexdigest() != manifest.get("serial_sha256"):
            raise ValueError(f"Serial hash mismatch in {directory}")
        within_run = defaultdict(list)
        for workload, threads, metric, unit, value in parse_measurements(raw.decode(errors="replace"), args.family):
            if threads < 1 or not math.isfinite(value) or value <= 0:
                raise ValueError(f"Invalid measurement in {directory}")
            within_run[(workload, threads, metric, unit)].append(value)
        if not within_run:
            raise ValueError(f"No complete {args.family} measurements in {directory}")
        for key, samples in within_run.items():
            values[key].append({"run": str(directory), "value": statistics.mean(samples),
                                "within_run_samples": samples})
        config_path = directory / "config.json"
        manifests.append({"run": str(directory), "manifest": manifest,
                          "config": json.loads(config_path.read_text()) if config_path.exists() else None})
    rows = []
    for key, samples in sorted(values.items()):
        workload, threads, metric, unit = key
        row = {"workload": workload, "threads": threads, "metric": metric, "unit": unit,
               "independent_trials": samples}
        row.update(compare([sample["value"] for sample in samples], targets.get(key), metric, args.minimum_trials))
        rows.append(row)
    report = {"schema_version": 1, "family": args.family, "system": args.system, "purpose": args.purpose,
              "kind": "new_raw_measurement_summary", "points": rows,
              "unmeasured_reference_points": [list(key) for key in sorted(targets.keys() - values.keys())],
              "trial_manifests": manifests,
              "method": "Within-run means; independent-run median; 5000-resample percentile bootstrap, seed 0. No clock corrections.",
              "limitations": ["Historical targets lack independent-trial uncertainty.",
                              "A numerical not_worse result requires a separate workload/hardware/configuration comparability audit.",
                              "Micro throughput reproduces the paper's thread_count / mean per-thread latency metric, not timed aggregate completions."]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(f"Wrote {len(rows)} points; {len(report['unmeasured_reference_points'])} reference points unmeasured: {args.output}")


if __name__ == "__main__":
    main()
