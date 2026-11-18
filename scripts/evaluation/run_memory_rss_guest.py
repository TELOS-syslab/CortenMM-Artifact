#!/usr/bin/env python3
"""Guest payload: prepare exact inputs, run repeated memory/RSS trials, retain evidence."""
import hashlib
import json
import os
import platform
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


def execution_order(repeat, offset, smaps):
    """Continue the same rotation when each repeat starts a fresh guest."""
    if repeat < 0 or offset < 0:
        raise ValueError('Order indices must be nonnegative')
    iteration = repeat + offset
    allocators = ['pt', 'tc'] if iteration % 2 == 0 else ['tc', 'pt']
    modes = ['none', 'status'] + (['smaps'] if smaps else [])
    shift = iteration % len(modes)
    return allocators, modes[shift:] + modes[:shift]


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


def verify_prepared_inputs(workload,root):
    before=json.loads((root/'inputs.json').read_text())
    for entry in before['files']:
        if identity(Path(entry['path']))!=entry:
            raise ValueError('Prepared input changed during RSS runs: '+entry['path'])
    verified=0
    if workload=='psearchy':
        manifest=before['corpus_manifest']
        if identity(Path(manifest['path']))!=manifest:
            raise ValueError('Original corpus manifest changed')
        expected=[]
        for line in Path(manifest['path']).read_text().splitlines():
            entry=json.loads(line);path=Path(entry['path']);expected.append(str(path))
            if 'symlink' in entry:
                if not path.is_symlink() or os.readlink(path)!=entry['symlink']:
                    raise ValueError('Prepared corpus symlink changed')
            elif identity(path)!=entry:
                raise ValueError('Prepared corpus file changed')
            verified+=1
        actual=[str(path)for path in Path('/root/linux-2.6.35').rglob('*')if path.is_file()or path.is_symlink()]
        if set(expected)!=set(actual):raise ValueError('Prepared corpus membership changed')
    (root/'inputs-verified.json').write_text(json.dumps(dict(status='passed',
        original_inputs_sha256=identity(root/'inputs.json')['sha256'],
        corpus_entries_verified=verified,workload=workload),indent=2)+'\n')


def main():
    root = Path('/results')
    config = json.loads((root / 'config.json').read_text())
    results = root / 'measurements'
    results.mkdir()
    records = []
    if config.get('full_descendants',False):
        (root/'guest-identity.json').write_text(json.dumps(dict(
            kind='linux_full_descendant_rss_guest',boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            system=platform.uname()._asdict(),guest_cpus=os.cpu_count(),
            allowed_cpus=sorted(os.sched_getaffinity(0)),meminfo=Path('/proc/meminfo').read_text()),indent=2)+'\n')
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
            order_offset = config.get('order_offset', 0)
            allocators, modes = execution_order(repeat, order_offset, config['smaps'])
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
                    if config.get('full_descendants', False):
                        argv.append('--full-descendants')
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
                        order_iteration=repeat + order_offset,
                        guest_cpus=os.cpu_count(), order=allocators, modes=modes), indent=2) + '\n')
                    record(output, rc)
                    if rc:
                        raise RuntimeError('RSS trial failed: ' + str(output))
    if config.get('full_descendants',False) and workload!='memory':
        verify_prepared_inputs(workload,results)
    (results / 'trials.json').write_text(json.dumps(records, indent=2) + '\n')


if __name__ == '__main__':
    main()
