"""Run matched profiling and control boots without mixing ordinary timings."""
import argparse
from pathlib import Path
import subprocess as sp
import sys
import time

from export import WIDTHS, observations, order
from export_cpu import phase_data


def check_boot(directory, system, repeat, mode):
    rows = observations(directory, system, repeat, mode)
    if mode != 'profile':
        return
    raw = directory / 'raw'
    if not raw.exists():
        # Unprivileged debugfs can read data but cannot restore guest root ownership.
        with (directory / 'extract.log').open('wb') as log:
            raw.mkdir()
            sp.run(['/usr/sbin/debugfs', '-R', f'rdump / {raw}', str(directory / 'profiles.img')],
                   check=True, stderr=log)
    for row in rows:
        app, n = row['workload'], row['workers']
        phase_data(raw / f'{app}-{n}', system, app, n)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guard', required=True, help='Executable host and lease check before each boot')
    parser.add_argument('--output', type=Path, default=Path('paired'))
    args = parser.parse_args()
    boot = Path(__file__).with_name('boot.py')
    for repeat in range(1, 6):
        widths = ','.join(map(str, order(WIDTHS, repeat)))
        for j, system in enumerate(order(('linux', 'adv'), repeat)):
            for mode in order(('profile', 'control'), repeat + j):
                directory = args.output / f'r{repeat}-{system}-{mode}'
                if not directory.exists():
                    sp.run([args.guard], check=True)
                    print(time.ctime(), directory, widths, flush=True)
                    sp.run([sys.executable, '-B', str(boot), system, '32', str(directory),
                            mode, widths], check=True)
                check_boot(directory, system, repeat, mode)
                print('passed', directory, flush=True)


if __name__ == '__main__':
    main()
