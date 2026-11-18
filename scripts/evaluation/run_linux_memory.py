#!/usr/bin/env python3
"""Collect one fresh, preserved diagnostic Linux parked MM observation.

Uses only the separate Linux diagnostic build. Outer frozen-ledger validation
is required for matrix acceptance. Run with exclusive ownership of the local benchmark slot.
"""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import subprocess
import time
import uuid

from linux_mm_snapshot import decode, require
import owned_process


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def newc(entries):
    result = bytearray()
    for inode, (name, mode, data, major, minor) in enumerate(entries + [('TRAILER!!!', 0, b'', 0, 0)], 1):
        filename = name.encode() + b'\0'
        fields = [inode, mode, 0, 0, 1, 0, len(data), 0, 0, major, minor, len(filename), 0]
        result.extend(b'070701' + ''.join(f'{value:08x}' for value in fields).encode() + filename)
        result.extend(b'\0' * (-len(result) % 4))
        result.extend(data)
        result.extend(b'\0' * (-len(result) % 4))
    return bytes(result)


class QMP:
    def __init__(self, path, log):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(10)
        self.socket.connect(str(path))
        self.stream = self.socket.makefile('rwb', buffering=0)
        self.log = log
        self.events = []
        self.read()
        self.execute('qmp_capabilities')

    def read(self):
        record = json.loads(self.stream.readline())
        self.log.write(json.dumps({'unix_ns': time.time_ns(), 'receive': record}) + '\n')
        self.log.flush()
        if 'event' in record:
            self.events.append(record)
        return record

    def execute(self, name):
        self.log.write(json.dumps({'unix_ns': time.time_ns(), 'send': name}) + '\n')
        self.log.flush()
        self.stream.write((json.dumps({'execute': name}) + '\n').encode())
        while True:
            record = self.read()
            if 'return' in record:
                return record['return']
            if 'error' in record:
                raise RuntimeError(str(record['error']))

    def close(self):
        self.stream.close()
        self.socket.close()


def parse_phase(lines, nonce, phase):
    first = lines[0].split()
    require(first[:3] == ['LINUX_MM_BEGIN', nonce, phase] and len(first) == 4, 'bad phase marker')
    pid, blocks, index = int(first[3]), {}, 1
    while index < len(lines):
        require(lines[index].startswith('LINUX_MM_BLOCK '), 'bad block marker')
        name = lines[index].split()[1]
        require(name not in blocks, 'duplicate guest block')
        index += 1
        data = []
        while index < len(lines) and lines[index] != 'LINUX_MM_END_BLOCK ' + name:
            data.append(lines[index])
            index += 1
        require(index < len(lines), 'unterminated guest block')
        blocks[name] = '\n'.join(data) + '\n'
        index += 1
    status = dict(line.split(':', 1) for line in blocks['status'].splitlines() if ':' in line)
    require([int(value) for value in status['NSpid'].split()] == [pid], 'unsupported PID namespace')
    vm_pte = re.fullmatch(r'\s*(\d+)\s+kB', status['VmPTE'])
    require(vm_pte is not None, 'invalid VmPTE units')
    tids = sorted(int(name.split('-')[1]) for name in blocks if name.startswith('stat-'))
    for tid in tids:
        stat = blocks['stat-' + str(tid)].rsplit(') ', 1)[1].split()
        require(stat[0] == 'S', 'guest thread is not sleeping')
        syscall = blocks['syscall-' + str(tid)].split()
        require(int(syscall[0]) == (0 if tid == pid else 202), 'thread not blocked in read/futex')
    stat = blocks['stat-' + str(pid)].rsplit(') ', 1)[1].split()
    maps = [[int(value, 16) for value in line.split()[0].split('-')] for line in blocks['maps'].splitlines()]
    return {'pid': pid, 'start_ticks': int(stat[19]), 'tids': tids, 'maps': maps,
            'proc_vm_pte_bytes': int(vm_pte.group(1))*1024, 'guest_boot_id': blocks['boot-id'].strip(),
            'raw_proc_blocks': blocks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build-receipt', type=Path, required=True)
    parser.add_argument('--probe', type=Path, required=True)
    parser.add_argument('--controller', type=Path, required=True)
    parser.add_argument('--qemu', type=Path, default=Path(shutil.which('qemu-system-x86_64') or '/usr/local/qemu/bin/qemu-system-x86_64'))
    parser.add_argument('--gdb', type=Path, default=Path(shutil.which('gdb') or '/usr/bin/gdb'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cpus', type=int, default=1)
    parser.add_argument('--threads', type=int, default=1)
    parser.add_argument('--memory-gib', type=int, default=2)
    parser.add_argument('--bytes', type=int, default=64*1024*1024)
    parser.add_argument('--layout', choices=('contiguous-balanced', 'contiguous-floor'), default='contiguous-balanced')
    parser.add_argument('--timeout', type=int, default=300)
    args = parser.parse_args()
    require(1 <= args.threads <= args.cpus <= 384 and args.memory_gib >= 2 and args.bytes % 4096 == 0 and args.bytes > 0,
            'invalid workload/guest configuration')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    record = {'schema_version': 1, 'kind': 'diagnostic_linux_parked_memory_observer', 'status': 'failed',
              'started_unix_ns': time.time_ns(), 'host_boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
              'hostname': socket.gethostname(), 'purpose': 'observer only; native/protocol joins are external',
              'trial_nonce': uuid.uuid4().hex, 'workload': vars(args).copy(), 'phases': {}}
    record['workload'] = {key: str(value) if isinstance(value, Path) else value for key, value in record['workload'].items()}
    process, qmp, qlog, owner = None, None, None, None
    sockets = [Path('/tmp') / ('lmm-' + record['trial_nonce'] + suffix) for suffix in ('.qmp', '.gdb')]
    require(not any(path.exists() for path in sockets), 'Owned socket path exists')
    try:
        build = json.loads(args.build_receipt.read_text())
        require(build['status'] == 'built', 'diagnostic build not complete')
        record['build_receipt_sha256'] = digest(args.build_receipt)
        record['products'] = {}
        for name, product in build['products'].items():
            require(digest(product['path']) == product['sha256'], 'diagnostic product changed: ' + name)
            record['products'][name] = product
        boot_identity = {}
        for script_name in ('extract-vmlinux', 'extract-ikconfig'):
            script = Path(build['source_root']) / 'scripts' / script_name
            target = output / (script_name + '.out')
            with target.open('xb') as stream, (output / (script_name + '.log')).open('xb') as log:
                result = subprocess.run(['sh', str(script), build['products']['bzImage']['path']],
                                        stdout=stream, stderr=log, timeout=60)
            require(result.returncode == 0, 'boot identity extraction failed: ' + script_name)
            boot_identity[script_name] = {'path': str(target), 'sha256': digest(target),
                                          'script_sha256': digest(script)}
        notes = subprocess.check_output(['readelf', '-n', boot_identity['extract-vmlinux']['path']], text=True)
        boot_id = re.search(r'Build ID: (\w+)', notes).group(1)
        require(boot_id == build['elf_build_id'], 'boot kernel ELF differs from symbol ELF')
        require(boot_identity['extract-ikconfig']['sha256'] == build['products']['config']['sha256'],
                'embedded config differs from build config')
        record['boot_identity'] = dict(boot_identity, elf_build_id=boot_id)
        entries = [(name, 0o040755, b'', 0, 0) for name in ('dev', 'proc', 'sys')]
        entries.append(('dev/console', 0o020600, b'', 5, 1))
        for name, path in [('memory_probe', args.probe), ('memory_controller', args.controller)]:
            record[name + '_sha256'] = digest(path)
            entries.append((name, 0o100755, path.read_bytes(), 0, 0))
        initrd = output / 'initramfs.cpio.gz'
        initrd.write_bytes(gzip.compress(newc(entries), mtime=0))
        record['initramfs_sha256'] = digest(initrd)
        helper = Path(__file__).with_name('linux_mm_gdb.py').resolve()
        record['helper_sha256'] = {str(path): digest(path) for path in
                                   (Path(__file__), helper, helper.with_name('linux_mm_snapshot.py'), helper.with_name('owned_process.py'))}
        frozen_helpers = output / 'helper-snapshots'
        frozen_helpers.mkdir()
        for path in record['helper_sha256']:
            shutil.copyfile(path, frozen_helpers / Path(path).name)
        command = [str(args.qemu.resolve(strict=True)), '-enable-kvm', '-cpu', 'host', '-machine', 'q35,kernel-irqchip=split',
                   '-smp', str(args.cpus), '-m', str(args.memory_gib) + 'G', '-kernel', build['products']['bzImage']['path'],
                   '-initrd', str(initrd), '-append', 'console=ttyS0 loglevel=4 panic=-1 rdinit=/memory_controller -- ' +
                   ' '.join([record['trial_nonce'], str(args.threads), str(args.bytes), args.layout]),
                   '-no-reboot', '-display', 'none', '-serial', 'stdio', '-monitor', 'none', '-nic', 'none',
                   '-qmp', 'unix:' + str(sockets[0]) + ',server=on,wait=off',
                   '-gdb', 'unix:' + str(sockets[1]) + ',server=on,wait=off', '-S']
        record['qemu_command'] = command
        (output / 'preparation.json').write_text(json.dumps(record, indent=2) + '\n')
        with (output / 'qemu.stderr').open('xb') as err, (output / 'serial.log').open('xb') as serial:
            process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, start_new_session=True, preexec_fn=owned_process.parent_death_guard(os.getpid()))
            owner = owned_process.owned(process, command[0], owned_process.identity(os.getpid()))
            (output / 'owned-qemu.json').write_text(json.dumps(owner, indent=2) + '\n')
            deadline = time.monotonic() + args.timeout
            while not sockets[0].exists():
                require(process.poll() is None and time.monotonic() < deadline, 'QEMU failed before QMP')
                time.sleep(0.02)
            qlog = (output / 'qmp.jsonl').open('x')
            qmp = QMP(sockets[0], qlog)
            require(qmp.execute('query-status')['status'] == 'prelaunch', 'Linux guest already running before QMP checks')
            cpus = sorted(qmp.execute('query-cpus-fast'), key=lambda row: row['cpu-index'])
            require(qmp.execute('query-kvm') == {'enabled': True, 'present': True}, 'Actual KVM not enabled')
            require([row['cpu-index'] for row in cpus] == list(range(args.cpus)), 'actual QEMU CPU indices differ')
            require(len({row['thread-id'] for row in cpus}) == args.cpus and all((Path('/proc') / str(process.pid) / 'task' / str(row['thread-id'])).exists() for row in cpus), 'QMP threads not uniquely owned')
            require(qmp.execute('query-memory-size-summary')['base-memory'] == args.memory_gib*1024**3,
                    'actual QEMU memory differs')
            allowed = sorted(os.sched_getaffinity(0))
            require(len(allowed) >= args.cpus, 'insufficient allowed host CPUs')
            record['vcpu_affinity'] = []
            for cpu, host_cpu in zip(cpus, allowed):
                os.sched_setaffinity(cpu['thread-id'], {host_cpu})
                require(os.sched_getaffinity(cpu['thread-id']) == {host_cpu}, 'vCPU affinity differs')
                record['vcpu_affinity'].append({'qmp': cpu, 'host_cpu': host_cpu, 'verified_affinity': sorted(os.sched_getaffinity(cpu['thread-id']))})
            qmp.execute('cont')
            selector = selectors.DefaultSelector()
            selector.register(process.stdout, selectors.EVENT_READ)
            buffer, phase_lines, current = b'', [], None
            saw_pass = False
            while time.monotonic() < deadline:
                if selector.select(0.2):
                    data = os.read(process.stdout.fileno(), 65536)
                    if not data:
                        break
                    serial.write(data); serial.flush(); buffer += data
                    while b'\n' in buffer:
                        raw, buffer = buffer.split(b'\n', 1)
                        line = raw.rstrip(b'\r').decode(errors='replace')
                        if line.startswith('LINUX_MM_FAIL '):
                            raise RuntimeError(line)
                        if line.startswith('LINUX_MM_BEGIN '):
                            require(current is None, 'nested phase')
                            current = line.split()[2]
                            require(current == ('BASELINE' if not record['phases'] else 'READY'), 'wrong phase sequence')
                            require(current not in record['phases'], 'duplicate parked phase')
                            phase_lines = [line]
                        elif line == f'LINUX_MM_OBSERVE {record["trial_nonce"]} {current}':
                            observed = parse_phase(phase_lines, record['trial_nonce'], current)
                            require(len(observed['tids']) == args.threads + 1, 'wrong actual worker count')
                            previous_events = len(qmp.events)
                            qmp.execute('stop')
                            require(qmp.execute('query-status')['status'] == 'paused', 'QEMU not paused')
                            require(any(event['event'] == 'STOP' for event in qmp.events[previous_events:]), 'missing QMP STOP event')
                            request = dict(observed, phase=current, trial_nonce=record['trial_nonce'], all_vcpus_stopped=True,
                                           build_receipt=str(args.build_receipt.resolve()),
                                           build_receipt_sha256=record['build_receipt_sha256'],
                                           output=str(output / (current.lower() + '-snapshot.json')))
                            request_path = output / (current.lower() + '-request.json')
                            request_path.write_text(json.dumps(request, indent=2) + '\n')
                            argv = [str(args.gdb.resolve(strict=True)), '--nx', '--nh', '--batch', '-iex', 'set auto-load off',
                                    build['products']['vmlinux']['path'], '-ex', 'set pagination off',
                                    '-ex', 'set may-write-memory off', '-ex', 'set may-write-registers off',
                                    '-ex', 'target remote ' + str(sockets[1]),
                                    '-ex', 'python import runpy; runpy.run_path(' + repr(str(helper)) + ', run_name="__main__")',
                                    '-ex', 'disconnect']
                            env = dict(os.environ, LINUX_MM_REQUEST=str(request_path))
                            with (output / (current.lower() + '-gdb.log')).open('xb') as log:
                                result = subprocess.run(argv, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=120)
                            require(result.returncode == 0, 'GDB collector failed; inspect preserved phase log')
                            captured = json.loads(Path(request['output']).read_text())
                            require(captured['status'] == 'read_only_collection_passed' and captured.get('repeat_identical'),
                                    'bad GDB collection: ' + captured.get('error', 'missing repeat gate'))
                            decoded = decode(captured['snapshot'])
                            captured_mm = captured['snapshot']['mm']
                            require(captured_mm, 'Empty process mm identity')
                            if record['phases']:
                                require(captured_mm == record['process_mm'], 'Process mm changed between parked phases')
                            else:
                                record['process_mm'] = captured_mm
                            require(qmp.execute('query-status')['status'] == 'paused', 'GDB disconnect resumed the VM')
                            record['phases'][current] = {'observed': observed, 'decoded': decoded,
                                                       'gdb_command': argv, 'snapshot_sha256': digest(request['output'])}
                            qmp.execute('cont')
                            process.stdin.write(f'ACK {record["trial_nonce"]} {current}\n'.encode()); process.stdin.flush()
                            current, phase_lines = None, []
                        elif current is not None:
                            phase_lines.append(line)
                        if line == 'LINUX_MM_GATE_PASS ' + record['trial_nonce']:
                            saw_pass = True
            require(saw_pass and set(record['phases']) == {'BASELINE', 'READY'}, 'missing complete native gate')
            process.wait(timeout=15)
            require(process.returncode == 0, 'QEMU did not exit normally')
            require((output / 'qemu.stderr').stat().st_size == 0, 'QEMU emitted stderr')
            for key in ('pid', 'start_ticks', 'tids', 'guest_boot_id'):
                require(record['phases']['BASELINE']['observed'][key] == record['phases']['READY']['observed'][key],
                        'target identity changed between phases')
            record['status'] = 'native_memory_collection_passed'
            for path, expected in record['helper_sha256'].items():
                require(digest(path) == expected, 'live helper changed during gate')
            for product in record['products'].values():
                require(digest(product['path']) == product['sha256'], 'diagnostic product changed during gate')
            before, after = (record['phases'][phase]['decoded'] for phase in ('BASELINE', 'READY'))
            record['delta_bytes'] = {key: after[key] - before[key] for key in
                                     ('vm_pte_bytes', 'reachable_aux_slot_bytes', 'rooted_pt_plus_aux_bytes')}
            record['paper_eligible'] = False
            record['paper_limitation'] = 'functional gate only; frozen full matrix and independent review required'
    except BaseException as error:
        record['status'] = 'failed'
        record['error'] = str(error)
    finally:
        if qmp:
            qmp.close()
        if qlog:
            qlog.close()
        signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.signal(signal.SIGINT, signal.SIG_IGN)
        if process and process.poll() is None:
            record['status'] = 'failed'
            record['forced_owned_cleanup'] = True
            try:
                if owner:
                    record['owned_cleanup'] = owned_process.terminate(owner, grace=5)
                else:
                    process.kill()
                process.wait(timeout=5)
            except BaseException as error:
                record['cleanup_error'] = repr(error)
                if process.poll() is None: process.kill(); process.wait(timeout=5)
        if process:
            record['qemu_returncode'] = process.returncode
        for path in sockets:
            path.unlink(missing_ok=True)
        record['raw_bindings'] = {str(path.relative_to(output)): {'bytes': path.stat().st_size, 'sha256': digest(path)}
                                  for path in output.rglob('*') if path.is_file() and path.name != 'result.json'}
        record['ended_unix_ns'] = time.time_ns()
        (output / 'result.json').write_text(json.dumps(record, indent=2) + '\n')
    print(json.dumps({'status': record['status'], 'output': str(output), 'error': record.get('error')}))
    return int(record['status'] != 'native_memory_collection_passed')


def interrupted(signum, frame):
    raise KeyboardInterrupt('interrupted by signal ' + str(signum))


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted); signal.signal(signal.SIGINT, interrupted)
    raise SystemExit(main())
