#!/usr/bin/env python3
"""Summarize every independent Radix trial, preserving failures and missing data."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics

# Two-sided 95% Student t critical values, indexed by degrees of freedom.
T95 = {1: 12.706205, 2: 4.302653, 3: 3.182446, 4: 2.776445, 5: 2.570582,
       6: 2.446912, 7: 2.364624, 8: 2.306004, 9: 2.262157, 10: 2.228139}


def summarize(plan_path):
    plan = json.loads(plan_path.read_text())
    groups = {}
    for trial in plan["trials"]:
        key = (trial["workload"], trial["mapping"], trial["contention"], trial["threads"])
        group = groups.setdefault(key, {"workload": key[0], "mapping": key[1], "contention": key[2],
                                       "threads": key[3], "attempts": [], "samples": []})
        path = Path(trial["output"]) / "result.json"
        attempt = {"trial": trial["id"], "repetition": trial["repetition"], "status": "unrun"}
        if path.exists():
            result = json.loads(path.read_text())
            attempt.update(status=result["status"], result_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            if result["status"] == "passed":
                measurement = result["measurement"]
                if measurement["threads"] != trial["threads"]:
                    raise ValueError("Thread mismatch: " + trial["id"])
                metric = "jobs_per_minute" if trial["workload"] == "metis" else "throughput_ops_per_us_last16"
                group["samples"].append(measurement[metric])
                group["metric"] = metric
                attempt["native_value"] = measurement[metric]
            else:
                attempt["error"] = result.get("error")
        group["attempts"].append(attempt)
    for group in groups.values():
        values = group.pop("samples")
        n = len(values)
        group.update(success_count=n, failed_count=sum(x["status"] == "error" for x in group["attempts"]),
                     unrun_count=sum(x["status"] == "unrun" for x in group["attempts"]))
        group["mean"] = statistics.mean(values) if n else None
        group["sample_stddev"] = statistics.stdev(values) if n > 1 else None
        group["ci95"] = None
        if n > 1 and n - 1 in T95:
            margin = T95[n - 1] * group["sample_stddev"] / n ** .5
            group["ci95"] = [group["mean"] - margin, group["mean"] + margin]
        group["complete"] = n == len(group["attempts"])
    return {"schema_version": 1, "plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(),
            "cpu_model": plan["cpu_model"], "cpus": plan["cpus"], "memory": plan["memory"],
            "timebase_calibrated": False, "units": "native hardcoded 2.25 GHz conversions, uncorrected",
            "ci_method": "two-sided 95% Student t across independent successful trials; unavailable for n<2 or n>11",
            "incomplete_semantics": "Statistics describe successful attempts only; failures and unrun trials remain explicit",
            "groups": list(groups.values())}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("plan", type=Path)
    p.add_argument("--output", type=Path)
    a = p.parse_args()
    text = json.dumps(summarize(a.plan), indent=2) + "\n"
    if a.output:
        with a.output.open("x") as output:
            output.write(text)
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
