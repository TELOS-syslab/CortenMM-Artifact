"""Replay the matched Dedup sweep and export the native jobs/hour readings."""
import argparse
import csv
import json
import math
from pathlib import Path
import re
import sys

from boot import dedup_command
from export import check, single, verify_vm

WIDTHS = (256, 64, 192, 320, 384, 128, 1, 2, 4, 8, 16, 32)
PRIMARY = ('base-pt', 'vpa-pt', 'adv-pt', 'linux-pt')
CONTROLS = ('adv-tc', 'linux-tc', 'rw-pt')


def rotate(items, start):
    pos = start % len(items)
    return items[pos:] + items[:pos]


def jobs():
    for extra in (False, True):
        for i in range(5):
            for j, n in enumerate(rotate(WIDTHS, 5 * i)):
                if extra and n == 64:
                    continue
                cells = CONTROLS if extra else PRIMARY + (CONTROLS if n == 64 else ())
                for label in rotate(cells[::-1] if i % 2 else cells, j + i // 2):
                    kernel, allocator = label.split('-')
                    yield f'r{i+1}-{n:03d}-{label}', n, kernel, allocator, i + 1


def rate(path, n, kernel, allocator):
    verify_vm(path, n)
    linux = kernel == 'linux'
    cmd, guest = json.loads((path / 'config.json').read_text())
    check(cmd[cmd.index('-smp')+1] == f'{n},sockets=1,cores={n},threads=1', path)
    flag, image = ('-kernel', 'common/bzImage') if linux else ('-cdrom', kernel + '.iso')
    check(cmd[cmd.index(flag)+1] == image, path)
    check(any('common/benchmark-disk.img,snapshot=on' in x for x in cmd), path)
    check(guest == dedup_command(linux, n, allocator, 'vdb' if linux else 'vdd'), path)
    text = (path / 'serial.log').read_bytes().decode(errors='replace').replace('\r', '')
    check((path / 'exit').read_text() == ('0' if linux else '33'), path)
    check(single(r'^FILE_RC=(.*)$', text) == '0', path)
    check(single(r'^Using (.*)$', text) == allocator + 'malloc', path)
    check(text.count('***TEST_START***') == text.count('***TEST_END***') == 1, path)
    _, run, end = text.split('\nCLOCK_START\n')
    check(not re.search('panic|Traceback|assertion failed|error:', run + end, re.I), path)
    check(all(s in run for s in ('767.71 MB', '156.06 MB', '4.92x', '4.07 KB',
                                 '68.25%', '242.51 MB', '151.89 MB', '2.67%')), path)
    clocks = json.loads((path / 'clocks.json').read_text())
    pairs = re.findall(r'^CLOCK_END (\d+) (\d+)$', text, re.M)
    check(len(clocks) == 2 and [list(map(int, pair)) for pair in pairs] == [c[1:] for c in clocks], path)
    for elapsed, cycles, ns in clocks:
        check(.99 <= cycles / (elapsed * 2.25) <= 1.01 and .99 <= ns / elapsed <= 1.01, path)
    value = float(single(rf'^\[Result Summary\]{n}, ([0-9.]+)\n?\*\*\*TEST_END\*\*\*$', run))
    check(value > 0 and math.isfinite(value) and '***TEST_START***' in run, path)
    return value


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runs', type=Path)
    parser.add_argument('--plan', action='store_true')
    args = parser.parse_args()
    if args.plan:
        for name, n, kernel, allocator, _ in jobs():
            print(kernel, n, args.runs / name, 'dedup', allocator)
    else:
        check({d.name for d in args.runs.iterdir()} == {j[0] for j in jobs()}, 'Unexpected boot set')
        rows = [(n, k, a, r, rate(args.runs / name, n, k, a)) for name, n, k, a, r in jobs()]
        writer = csv.writer(sys.stdout, lineterminator='\n')
        writer.writerow(['workers', 'kernel', 'allocator', 'repeat', 'jobs_per_hour'])
        writer.writerows(sorted(rows))
