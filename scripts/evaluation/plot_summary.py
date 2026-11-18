#!/usr/bin/env python3
"""Plot measured summary points and uncertainty; never fill missing results."""

import argparse
import json
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args()
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    reports = [json.loads(path.read_text()) for path in args.reports]
    args.output.mkdir(parents=True, exist_ok=True)
    keys = sorted({(report["family"], point["workload"], point["metric"], point["unit"])
                   for report in reports for point in report["points"]})
    for family, workload, metric, unit in keys:
        figure, axis = plt.subplots(figsize=(6.4, 4.0), layout="constrained")
        for report in reports:
            if report["family"] != family:
                continue
            points = sorted((point for point in report["points"] if
                             (point["workload"], point["metric"], point["unit"]) == (workload, metric, unit)),
                            key=lambda point: point["threads"])
            if not points:
                continue
            x = [point["threads"] for point in points]
            y = [point["median"] for point in points]
            purpose = " (diagnostic)" if report.get("purpose") != "evaluation" else ""
            line, = axis.plot(x, y, "o-", markersize=4, label=report["system"] + purpose)
            # Do not draw zero-width confidence bars for runs lacking enough trials.
            known = [point for point in points if point.get("median_ci95")]
            if known:
                axis.errorbar([point["threads"] for point in known], [point["median"] for point in known],
                              yerr=[[point["median"] - point["median_ci95"][0] for point in known],
                                    [point["median_ci95"][1] - point["median"] for point in known]],
                              fmt="none", color=line.get_color(), capsize=3)
            reference = [point for point in points if point.get("paper_target") is not None]
            if reference:
                axis.plot([point["threads"] for point in reference], [point["paper_target"] for point in reference],
                          ":", color=line.get_color(), alpha=0.65, label=report["system"] + " historical")
        axis.set(xlabel="Threads", ylabel=f"{metric.replace('_', ' ').capitalize()} ({unit})", title=workload)
        axis.grid(alpha=0.2)
        axis.legend(fontsize=8)
        name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", family + "_" + workload)
        for extension in ["pdf", "png"]:
            destination = args.output / f"{name}.{extension}"
            if destination.exists():
                raise FileExistsError(destination)
            figure.savefig(destination, dpi=180)
        plt.close(figure)
    print(f"Plotted {len(keys)} measured workload series into {args.output}")


if __name__ == "__main__":
    main()
