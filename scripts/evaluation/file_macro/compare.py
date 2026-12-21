"""Evaluate the 32-worker goal on one complete, matched file macro series."""
import argparse
from pathlib import Path
from statistics import median

from export import check, read_trials


def compare(root):
    """Use ordinary rates only. Require five boots and both diagnostics."""
    trials, transport = read_trials(root)
    rates = {}
    for row in trials:
        if row['workers'] == 32 and 'rate' in row:
            key = row['workload'], row['system'].removeprefix('corten-')
            rates.setdefault(key, []).append(row['rate'])
    print('32 workers, five boots per system, Apache transport', transport)
    print('Workload    Kernel       Median     Linux     Ratio   Goal')
    passed = True
    for system in ('adv', 'rw'):
        for app in ('apache', 'leveldb'):
            points, baseline = rates[app, system], rates[app, 'linux']
            check(len(points) == len(baseline) == 5, 'Missing observations')
            value, linux = median(points), median(baseline)
            ok = value >= 2 * linux
            passed &= ok
            print(f"{app:10}  {system:6}  {value:11.2f} {linux:9.2f}  "
                  f"{value/linux:7.3f}  {'PASS' if ok else 'OPEN'}")
    return passed


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results', type=Path)
    raise SystemExit(0 if compare(parser.parse_args().results) else 1)
