#!/usr/bin/env python3
"""Guest payload: prepare exact inputs, run repeated memory/RSS trials, retain evidence."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def identity(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest.hexdigest()}


def prepare(workload, root):
    data = Path('/benchmark/bin/vm_scale_bench_data')
    manifest = {'preparation_outside_measurement': True, 'files': []}
    if workload == 'dedup':
        target = Path('/root/800MB.txt')
        shutil.copyfile(data / '800MB.txt', target)
        manifest['files'].append(identity(target))
    elif workload == 'psearchy':
        target = Path('/root/linux-2.6.35')
        shutil.copytree(data / 'linux-2.6.35', target, symlinks=True)
        index = Path('/benchmark/bin/psearchy/linux_files_index')
        manifest['files'].append(identity(index))
        count, size = 0, 0
        with (root / 'corpus.jsonl').open('w') as stream:
            for path in sorted(target.rglob('*')):
                if path.is_symlink():
                    entry = {'path': str(path), 'symlink': os.readlink(path)}
                elif path.is_file():
                    entry = identity(path)
                    count += 1
                    size += entry['bytes']
                else:
                    continue
                stream.write(json.dumps(entry) + '\n')
        # The exact index is retained separately; validate its absolute paths before timing.
        paths = index.read_text().splitlines()
        missing = [path for path in paths if not Path(path).is_file()]
        if missing:
            raise RuntimeError('Index references unavailable paths: ' + repr(missing[:5]))
        manifest.update(corpus_file_count=count, corpus_bytes=size, index_lines=len(paths),
                        corpus_manifest=identity(root / 'corpus.jsonl'))
    (root / 'inputs.json').write_text(json.dumps(manifest, indent=2) + '\n')


def main():
    root = Path('/results')
    config = json.loads((root / 'config.json').read_text())
    results = root / 'measurements'
    results.mkdir()
    records = []
    def record(output, rc):
        records.append(dict(output=str(output.relative_to(root)), exit_status=rc))
        (results / 'trials.json').write_text(json.dumps(records, indent=2) + '\n')

    workload = config['workload']
    if workload != 'memory':
        prepare(workload, results)
    for repeat in range(config['repeats']):
        for threads in config['threads']:
            if workload == 'memory':
                for layout in config['layouts']:
                    output = results / f'memory-{threads}-{layout}-r{repeat + 1}'
                    argv = [sys.executable, str(root / 'collect_memory.py'), '--probe', str(root / 'memory_probe'),
                            '--output', str(output), '--threads', str(threads), '--bytes', str(config['bytes']),
                            '--system-label', config['system'],
                            '--boot-run-id', config.get('boot_run_id', 'legacy-unrecorded'),
                            '--layout', layout, '--affinity', config['affinity'], '--timeout', str(config['timeout'])]
                    rc = subprocess.run(argv).returncode
                    record(output, rc)
                    if rc:
                        raise RuntimeError('Memory trial failed: ' + str(output))
                continue
            # Rotate allocator and sampling order between repeats to expose order effects.
            allocators = ['pt', 'tc'] if repeat % 2 == 0 else ['tc', 'pt']
            modes = ['none', 'status'] + (['smaps'] if config['smaps'] else [])
            modes = modes[repeat % len(modes):] + modes[:repeat % len(modes)]
            for allocator in allocators:
                binary = Path('/benchmark/bin') / workload / (('dedup' if workload == 'dedup' else 'pedsort') + ('-tc' if allocator == 'tc' else ''))
                for mode in modes:
                    output = results / f'{workload}-{allocator}-{threads}-{mode}-r{repeat + 1}'
                    stdin = None
                    if workload == 'dedup':
                        product = Path('/test/output.dat.ddp')
                        product.unlink(missing_ok=True)
                        command = [str(binary), '-c', '-p', '-v', '-t', str(threads), '-i', '/root/800MB.txt', '-o', str(product)]
                    else:
                        database = Path('/benchmark/test_db')
                        if database.exists():
                            shutil.rmtree(database)
                        database.mkdir()
                        for number in range(threads):
                            (database / ('db' + str(number))).mkdir()
                        command = [str(binary), '-t', str(database / 'db'), '-c', str(threads), '-m', '512']
                        stdin = Path('/benchmark/bin/psearchy/linux_files_index').open('rb')
                    argv = [sys.executable, str(root / 'collect_rss.py'), '--output', str(output),
                            '--workload-id', f'{workload}-{allocator}', '--threads', str(threads),
                            '--system-label', config['system'],
                            '--boot-run-id', config.get('boot_run_id', 'legacy-unrecorded'),
                            '--proc-profile', 'linux' if config['system'] == 'linux' else 'corten',
                            '--interval-ms', str(config['interval_ms']), '--timeout', str(config['timeout'])]
                    if mode == 'none':
                        argv.append('--no-sampling')
                    elif mode == 'smaps':
                        argv.append('--smaps-rollup')
                    try:
                        rc = subprocess.run(argv + ['--'] + command, stdin=stdin).returncode
                    finally:
                        if stdin is not None:
                            stdin.close()
                    (output / 'workload.json').write_text(json.dumps(dict(binary=identity(binary),
                        repeat=repeat + 1, allocator=allocator, sampling=mode, threads=threads,
                        guest_cpus=os.cpu_count(), order=allocators, modes=modes), indent=2) + '\n')
                    record(output, rc)
                    if rc:
                        raise RuntimeError('RSS trial failed: ' + str(output))
    (results / 'trials.json').write_text(json.dumps(records, indent=2) + '\n')


if __name__ == '__main__':
    main()
