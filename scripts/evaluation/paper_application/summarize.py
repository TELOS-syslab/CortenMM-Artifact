"""Original native independent-boot statistics."""
import random
import statistics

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
