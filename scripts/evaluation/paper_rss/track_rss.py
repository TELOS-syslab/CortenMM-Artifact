"""Track Linux resident memory for Dedup and Psearchy in a disposable guest."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

APPS = ('dedup', 'psearchy')
ROUNDS = range(1, 6)
BIN = Path('/benchmark/bin')


def require(ok, why):
    if not ok:
        raise ValueError(why)


def trials(repeat):
    # The pilot and first measured boot use the same order.
    reverse = repeat != 0 and repeat % 2 == 0
    for alloc in (('tc', 'pt') if reverse else ('pt', 'tc')):
        for mode in (('status', 'none') if reverse else ('none', 'status')):
            yield alloc, mode


def command(app, alloc):
    if app == 'dedup':
        binary = BIN / 'dedup/dedup'
        args = ['-c', '-p', '-v', '-t', '64', '-i', '/root/800MB.txt', '-o', '/test/output.dat.ddp']
    else:
        binary = BIN / 'psearchy/pedsort'
        args = ['-t', '/benchmark/test_db/db', '-c', '64', '-m', '512']
    return [str(binary) + ('-tc' if alloc == 'tc' else ''), *args]


def guest(app, repeat, output):
    from collect_rss_tree import collect

    require(os.cpu_count() == 64 and os.sched_getaffinity(0) == set(range(64)), 'Expected 64 vCPUs')
    output.mkdir(parents=True)
    data = BIN / 'vm_scale_bench_data'
    root = Path('/root')
    index = BIN / 'psearchy/linux_files_index'
    if app == 'dedup':
        subprocess.run(['cp', data / '800MB.txt', root], check=True)
        require((root / '800MB.txt').stat().st_size == 805000000, 'Incorrect Dedup input')
    else:
        subprocess.run(['cp', '-r', data / 'linux-2.6.35', root], check=True)
        paths = index.read_text().splitlines()
        size = sum(Path(p).stat().st_size for p in paths)
        require(len(paths) == len(set(paths)) == 33315 and size == 386027613, 'Incorrect corpus')
        (output / 'input').write_text(json.dumps([len(paths), size]))

    for alloc, mode in trials(repeat):
        trial = output / f'{alloc}-{mode}'
        if app == 'dedup':
            Path('/test/output.dat.ddp').unlink(missing_ok=True)
        else:
            db = Path('/benchmark/test_db')
            if db.exists():
                shutil.rmtree(db)
            db.mkdir()
            for i in range(64):
                (db / f'db{i}').mkdir()
            with index.open('rb') as stream:
                os.dup2(stream.fileno(), 0)
        args = SimpleNamespace(workload_id=app, proc_profile='linux', system_label='linux',
                               threads=64, interval_ms=20, timeout=60, smaps_rollup=False,
                               output=trial, no_sampling=mode == 'none', boot_run_id=f'{app}-{repeat}')
        require(collect(args, command(app, alloc)) == 0, trial)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workload', choices=APPS)
    parser.add_argument('round', type=int, choices=[0, *ROUNDS])
    options = parser.parse_args()
    output = Path('/root/rss')
    destination = Path('/rss/results')
    require(os.path.ismount('/rss') and not destination.exists() and not output.exists(),
            'Expected a fresh guest with the RSS results disk mounted at /rss')
    try:
        guest(options.workload, options.round, output)
    finally:
        # Keep disk I/O outside the timed runs, including when a trial fails.
        if output.is_dir():
            shutil.copytree(output, destination)
            os.sync()
