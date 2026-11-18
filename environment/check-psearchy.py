#!/usr/bin/env python3
"""Bounded original/rebuilt smoke; preserve all output for comparison."""
import json
from pathlib import Path
import subprocess
import sys

out = Path(sys.argv[1]).resolve()
source = Path('/root/mm-scalability-benchmark/mosbench/psearchy')
corpus = sorted(Path('/root/linux-2.6.35/kernel').glob('*.c'))[:20]
(out / 'validation').mkdir(exist_ok=True)
report = {}
for origin, directory in [('original', source / 'mkdb'), ('rebuilt', out / 'source')]:
    for variant in ['pedsort', 'pedsort-tc']:
        run = out / 'validation' / (origin + '-' + variant)
        run.mkdir(exist_ok=True)
        (run / 'db0').mkdir(exist_ok=True)
        args = [str(directory / variant), '-t', str(run / 'db'), '-c', '1', '-m', '16']
        result = subprocess.run(args, input=''.join(str(p)+'\n' for p in corpus), cwd=source,
                                text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=45)
        (run / 'stdout.txt').write_text(result.stdout)
        files = {str(p.relative_to(run)): {'size':p.stat().st_size}
                 for p in run.rglob('*') if p.is_file() and p.name != 'stdout.txt'}
        report[origin + '-' + variant] = {'command':args,'returncode':result.returncode,'files':files}
(out / 'validation' / 'result.json').write_text(json.dumps({'corpus':list(map(str,corpus)),'runs':report},indent=2)+'\n')
print(json.dumps(report,indent=2))
assert all(run['returncode'] == 0 for run in report.values())
