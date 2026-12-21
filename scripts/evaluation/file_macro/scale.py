"""Matched-vCPU Apache and LevelDB scaling. Run on an isolated, leased machine."""
import argparse
import csv
from pathlib import Path
import subprocess as sp
import sys
import time

from export import check, observations, order, single
from export_cpu import phase_data

COUNTS = (1, 2, 4, 8, 16, 32, 64, 128, 192, 256, 320, 384)
KERNELS = ('linux', 'adv', 'rw', 'base', 'vpa')
CELLS = tuple((s, 'control') for s in KERNELS) + (('linux', 'profile'), ('adv', 'profile'))


def jobs():
    for r in range(1, 6):
        for i, n in enumerate(order(COUNTS, r)):
            sequence = order(CELLS, (r-1)*3+i+1)
            for s, mode in (sequence if r % 2 else reversed(sequence)):
                yield r, n, s, mode


def name(r, n, system, mode):
    return f'r{r}-{n:03d}-{system}-{mode}'


def validate(d, r, n, system, mode, extract=False):
    rows = observations(d, system, r, mode, scale=n)
    if mode == 'profile':
        raw = d/'raw'
        if extract and not raw.exists():
            raw.mkdir()
            with (d/'extract.log').open('wb') as log:
                sp.run(['/usr/sbin/debugfs', '-R', f'rdump / {raw}', str(d/'profiles.img')],
                       check=True, stderr=log)
        for row in rows:
            app = row['workload']
            row['cpu'] = phase_data(raw/f'{app}-{n}', system, app, n, scale=True)
    return rows


def launch(d, job, guard):
    r, n, system, mode = job
    sp.run([guard], check=True)
    print(time.ctime(), d, flush=True)
    boot = Path(__file__).with_name('boot.py')
    cmd = [sys.executable, '-B', str(boot), system, str(n), str(d), 'scale-'+mode, str(n)]
    overlap = False
    with sp.Popen(cmd) as proc:
        while proc.poll() is None:
            guests = sp.run(['ps', '-C', 'qemu-system-x86_64', '-o', 'ppid='],
                            capture_output=True, text=True).stdout.split()
            overlap |= any(int(parent) != proc.pid for parent in guests)
            time.sleep(.5)
    if overlap:
        # A complete log may still be inadmissible. Keep it outside the
        # directory that run() will validate and reuse on the next invocation.
        excluded = d.parent.parent / 'failed'
        excluded.mkdir(exist_ok=True)
        dst = excluded / f'overlap-{time.time_ns()}-{d.name}'
        d.rename(dst)
        raise ValueError(f'concurrent guest, set aside {dst}')
    check(proc.returncode == 0, d)
    return validate(d, *job, extract=True)


def run(root, guard):
    for job in jobs():
        d = root/name(*job)
        if d.exists():
            validate(d, *job)
            continue
        if (root/'STOP').exists():
            return
        rows = launch(d, job, guard)
        print('Passed', d, *(round(row['rate'], 2) for row in rows), flush=True)


def export(root, output):
    rates, profiles, traces, overhead = [], [], [], []
    sizes = set()
    controls = {}
    for job in sorted(jobs(), key=lambda x: x[-1]):
        r, n, system, mode = job
        d = root/name(*job)
        sizes.add(single(r'^Ready (\d+)$', (d/'serial.log').read_text(errors='replace')))
        for row in validate(d, *job):
            app = row['workload']
            key = r, n, system, app
            if mode == 'control':
                if system == 'vpa':
                    row['system'] = 'corten-adv-vpa'
                rates.append(row)
                controls[key] = row['rate']
                continue
            weights, extra = row['cpu']
            info = dict(system=row['system'], workload=app, workers=n, repeat=r)
            pair = dict(control_rate=controls[key], profile_rate=row['rate'])
            profiles.append(dict(**info, **weights, **{k: extra.get(k, '') for k in
                                 ('unknown_with_munmap','mapping_rwsem','mmap_entries','munmap_entries')}, **pair))
            traces.append(dict(**info, **extra))
            overhead.append(dict(**info, **pair, time_per_operation_change_pct=100*(controls[key]/row['rate']-1)))
    check(len(sizes) == 1 and len(rates) == len(controls) == 600 and len(profiles) == 240, 'incomplete sweep')
    output.mkdir(parents=True, exist_ok=True)
    (output/'http-transport.txt').write_text('unix\n')
    for label, rows in [('rates', rates), ('cpu-weights', profiles), ('traces', traces), ('overhead', overhead)]:
        with (output/f'file-{label}.csv').open('w', newline='') as stream:
            writer = csv.DictWriter(stream, dict.fromkeys(k for row in rows for k in row), lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--guard', help='Host and lease check executable, run before every new boot')
    action.add_argument('--export', type=Path, help='Replay the completed sweep offline into this directory')
    args = parser.parse_args()
    if args.export:
        export(args.root, args.export)
    else:
        run(args.root, args.guard)
