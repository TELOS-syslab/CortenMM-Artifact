#!/usr/bin/env python3
import json
from pathlib import Path
import subprocess
import sys
out = Path(sys.argv[1])
result = json.loads((out/'validation/result.json').read_text())
logical = {}
for name, run in result['runs'].items():
    logical[name] = {}
    for file in run['files']:
        path = out/'validation'/name/file
        if '.db' in path.name:
            lines = subprocess.check_output([str(out/'dbdump'), str(path)]).splitlines()
            data = b'\n'.join(sorted(lines)) + b'\n'
        else:
            data = path.read_bytes()
        logical[name][file] = data
assert all(item == next(iter(logical.values())) for item in logical.values()), logical
(out/'validation/logical-comparison.json').write_text(json.dumps({'matched': True, 'runs': len(logical), 'files': len(next(iter(logical.values())))},indent=2)+'\n')
print('All original/rebuilt ptmalloc/tcmalloc postings and logical database records match.')
