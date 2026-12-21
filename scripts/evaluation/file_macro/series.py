"""Run one admitted boot at a time. The caller supplies the host admission check."""
import argparse
from pathlib import Path
import subprocess
import time

from export import WIDTHS, SYSTEMS, observations, order


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guard', required=True, help='Executable host and lease check before each guest')
    parser.add_argument('--output', type=Path, default=Path('results'))
    parser.add_argument('--gates', action='store_true')
    args = parser.parse_args()
    for repeat in ([0] if args.gates else range(1, 6)):
        systems = SYSTEMS if not repeat else order(SYSTEMS, repeat)
        for system in systems:
            name = f'r{repeat}-{system}' if repeat else f'gate-{system}'
            directory = args.output/name
            if repeat:
                observations(args.output/f'gate-{system}', system, 0)
            if not directory.exists():
                subprocess.run([args.guard], check=True)
                widths = order(WIDTHS, repeat) if repeat else (1, 32)
                print(time.ctime(), name, widths, flush=True)
                subprocess.run(['python3','-B',str(Path(__file__).with_name('boot.py')),system,'32',
                                str(directory),'measure' if repeat else 'gate',','.join(map(str,widths))],
                               check=True)
            observations(directory, system, repeat)
            print('passed', name, flush=True)


if __name__ == '__main__':
    main()
