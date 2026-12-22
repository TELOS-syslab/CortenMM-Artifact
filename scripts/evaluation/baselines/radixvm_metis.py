#!/usr/bin/env python3
"""Run pinned RadixVM Metis or single-core microbenchmarks and replay saved boots."""
import argparse
import csv
import json
import os
from pathlib import Path
import re
import selectors
import socket
import subprocess
import sys
import tempfile
import time

from run_radixvm import guest_command, qmp_command, qmp_tsc_frequency, validate_output


WORKERS = (1, 2, 4, 8, 16, 32, 64, 128, 192, 256, 320, 384)
HZ = 2_250_000_000
PROMPT = rb'(?:^|[\r\n])\$ ?$'
FAILURE = re.compile(rb'panic:|Abort\.|assertion failed|exec [^\r\n]+ failed|setaffinity err|'
                     rb'pthread_create failed|mmap failed|munmap failed|vmap::insert: no unmapped areas|'
                     rb'not implemented:|Incorrect number of|fork failed', re.I)
CASES = {
    'pf': 'PF LOW_CONTENTION', 'mmap': 'MMAP UNFIXED', 'mmap_pf': 'MMAP_PF UNFIXED',
    'munmap': 'MUNMAP LOW_CONTENTION', 'munmap_virt': 'MUNMAP_VIRT LOW_CONTENTION',
}


def workloads(repeat):
    if not repeat:
        return ['metis']
    # Match the relative order of the five single-threaded cases in each round.
    order = list(CASES)
    cut = (0, -2, -3)[(repeat - 1) // 2]
    order = order[cut:] + order[:cut]
    return order if repeat % 2 else order[::-1]


def panel_commands(n, repeat):
    return [guest_command(case, n) + '; echo FINISHED\n' for case in workloads(repeat)]


def micro_latencies(raw, repeat):
    results = {}
    parts = re.split(rb'[\r\n]FINISHED\r?\n', raw)
    if len(parts) != len(CASES) + 1 or FAILURE.search(raw):
        raise ValueError('Incomplete microbenchmark panel')
    for case, part in zip(workloads(repeat), parts):
        if (part.count(guest_command(case, 1).encode() + b'; echo FINISHED') != 1 or
                part.count(f'***{CASES[case]}***'.encode()) != 1):
            raise ValueError('Unexpected single-threaded case or order')
        results[case] = validate_output(part, case, 1)['latency_ns']
    return results


def memory_mib(n):
    # Leave room for the PCI hole below RadixVM's 320 GiB direct-map limit.
    return max(64, min(256, 2 * n)) * 1024


def check_map(raw):
    regions = re.findall(rb'^e820:\s+0x[\da-f]+-(0x[\da-f]+)\s+(usable|reserved)\r?$', raw, re.M | re.I)
    usable = [int(end, 16) for end, kind in regions if kind == b'usable']
    if len(regions) != raw.count(b'e820:') or not usable or max(usable) >= 320 * 1024**3:
        raise ValueError('Missing or out-of-range E820 memory map')


def check_clock(raw, journal, index):
    """Compare guest TSC cycles with host time between receipt of the two markers."""
    offset, previous = 0, -1
    arrivals = {}
    for record in journal:
        stamp = record['monotonic_ns']
        if record['offset'] != offset or record['bytes'] <= 0 or stamp <= previous:
            raise ValueError('Invalid serial clock trace')
        offset += record['bytes']
        arrivals[offset] = stamp
        previous = stamp
    if offset != len(raw):
        raise ValueError('Incomplete serial clock trace')
    nonce = f'{index:016d}'.encode()
    start, end = (b'RCLK_' + which + b'_' + nonce + b'\r\n' for which in (b'S', b'E'))
    a, b = raw.index(start) + len(start), raw.index(end) + len(end)
    cycles = re.fullmatch(rb'(\d+) cycles\r\n', raw[a:b-len(end)])
    if not cycles or raw.count(start) != 1 or raw.count(end) != 1:
        raise ValueError('Missing or duplicate clock reading')
    t0, t1 = (next(t for pos, t in arrivals.items() if pos >= cut) for cut in (a, b))
    seconds = (t1 - t0) / 1e9
    if not .98 <= seconds <= 1.05 or not .99 <= int(cycles[1]) / (HZ * seconds) <= 1.01:
        raise ValueError('Guest and host clocks disagree')
    return dict(start_receive_monotonic_ns=t0, end_receive_monotonic_ns=t1,
                raw_cycles=int(cycles[1]), host_seconds=seconds)


def measured_ms(raw, n):
    expected = [f'# --cores={n}'.encode(), b'# --size=1600M', b'# --malloc=8M',
                b'Total words: 419430400', b'FINISHED']
    lines = raw.splitlines()
    if FAILURE.search(raw) or any(lines.count(line) != 1 for line in expected):
        raise ValueError('Invalid Metis configuration, result or completion marker')
    return validate_output(raw, 'metis', n)['milliseconds']


def resume_pinned(path, process, n):
    deadline = time.monotonic() + 35
    while not path.exists():
        if process.poll() is not None or time.monotonic() >= deadline:
            raise RuntimeError('QMP unavailable')
        time.sleep(.05)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(15)
        sock.connect(str(path))
        with sock.makefile('rwb') as stream:
            if 'QMP' not in json.loads(stream.readline()):
                raise RuntimeError('Missing QMP greeting')
            qmp_command(stream, 'qmp_capabilities')
            cpus = qmp_command(stream, 'query-cpus-fast')
            if not qmp_command(stream, 'query-kvm')['enabled'] or sorted(
                    c['cpu-index'] for c in cpus) != list(range(n)):
                raise RuntimeError('Incorrect KVM topology')
            for cpu in cpus:
                if qmp_tsc_frequency(stream, cpu)['return'] != HZ:
                    raise RuntimeError('Unexpected TSC frequency')
                tid, affinity = cpu['thread-id'], {cpu['cpu-index']}
                os.sched_setaffinity(tid, affinity)
                if os.sched_getaffinity(tid) != affinity:
                    raise RuntimeError('Failed vCPU pinning')
            qmp_command(stream, 'cont')


def other_jobs(pid=None):
    listing = subprocess.run(['ps', '-C', 'qemu-system-x86_64,rustc,cc1,cc1plus,ld.lld',
                              '-o', 'pid='], capture_output=True, text=True)
    if listing.returncode not in (0, 1) or listing.stderr:
        raise RuntimeError('Cannot check host activity')
    return set(listing.stdout.split()) - {str(pid)}


def trial(args):
    n, path = args.workers, args.output
    if other_jobs():
        raise RuntimeError('Host busy')
    path.mkdir(parents=True)
    panel = panel_commands(n, args.repeat)
    with tempfile.TemporaryDirectory() as tmp, selectors.DefaultSelector() as selector, \
            (path / 'serial.log').open('wb', buffering=0) as log, (path / 'qemu.log').open('wb') as err:
        qmp = Path(tmp) / 'q'
        launch = [args.qemu, '-enable-kvm', '-machine', 'q35,kernel-irqchip=split', '-cpu',
                  f'host,migratable=no,+invtsc,tsc-frequency={HZ}', '-smp', f'{n},sockets=1',
                  '-m', str(memory_mib(n)), '-display', 'none', '-monitor', 'none', '-serial', 'stdio',
                  '-no-reboot', '-net', 'none', '-qmp', f'unix:{qmp},server=on,wait=off',
                  '-kernel', args.kernel, '-S']
        (path / 'command').write_text(' '.join(launch) + '\n' + ''.join(panel))
        vm = subprocess.Popen(launch, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        selector.register(vm.stdout, selectors.EVENT_READ)

        def receive(pattern, timeout, clock=False):
            raw, journal = bytearray(), []
            deadline, poll = time.monotonic() + timeout, 0
            while time.monotonic() < deadline:
                if not clock and time.monotonic() >= poll:
                    if other_jobs(vm.pid):
                        raise RuntimeError('Concurrent job')
                    poll = time.monotonic() + .7
                if not selector.select(.5):
                    continue
                chunk = os.read(vm.stdout.fileno(), 65536)
                journal.append(dict(offset=len(raw), bytes=len(chunk), monotonic_ns=time.monotonic_ns()))
                log.write(chunk)
                raw.extend(chunk)
                if not chunk or FAILURE.search(raw[-4096:]):
                    raise RuntimeError('Guest failed')
                if re.search(pattern, raw[-1024:]):
                    return bytes(raw), journal
            raise TimeoutError(path)

        def send(line):
            vm.stdin.write(line.encode())
            vm.stdin.flush()

        def clock(index):
            send(f'./time @ {index:016d}\n')
            raw, journal = receive(PROMPT, 10, clock=True)
            (path / f'clock{index}.json').write_text(json.dumps(journal))
            return check_clock(raw, journal, index)

        try:
            resume_pinned(qmp, vm, n)
            check_map(receive(PROMPT, 110)[0])
            before = clock(1)
            output = bytearray()
            for command in panel:
                send(command)
                raw, _ = receive(rb'[\r\n]FINISHED\r?\n', 160)
                output.extend(raw)
                if not re.search(PROMPT, raw):
                    receive(PROMPT, 8)
            result = dict(workers=n, before=before, after=clock(2))
            if args.repeat:
                result['latencies'] = micro_latencies(output, args.repeat)
            else:
                result['ms'] = measured_ms(output, n)
            (path / 'result.json').write_text(json.dumps(result, indent=2))
        finally:
            vm.terminate()
            try:
                vm.wait(8)
            except subprocess.TimeoutExpired:
                vm.kill()
                vm.wait()


def replay(path, n, repeat=0):
    raw = (path / 'serial.log').read_bytes()
    check_map(raw)
    config = (path / 'command').read_text()
    if any(token not in config for token in (f'-smp {n},sockets=1 ', f'-m {memory_mib(n)} ',
                                              f'tsc-frequency={HZ} ', ''.join(panel_commands(n, repeat)))):
        raise ValueError(f'Wrong launch settings in {path}')
    result = json.loads((path / 'result.json').read_text())
    value = micro_latencies(raw, repeat) if repeat else measured_ms(raw, n)
    if result['workers'] != n or result['latencies' if repeat else 'ms'] != value:
        raise ValueError(f'Mismatched native result in {path}')
    for index, key in enumerate(('before', 'after'), 1):
        journal = json.loads((path / f'clock{index}.json').read_text())
        size = sum(record['bytes'] for record in journal)
        pos = raw.index(f'./time @ {index:016d}'.encode())
        # The shell's trailing prompt space can arrive in either read.
        end = raw.index(b'$', pos) + 1
        for stop in (end, end+1):
            start = stop - size
            if stop > len(raw) or start not in (pos, pos-1):
                continue
            try:
                check = check_clock(raw[start:stop], journal, index)
            except ValueError:
                continue
            if all(result[key][k] == v for k, v in check.items()):
                break
        else:
            raise ValueError(f'Invalid {key} clock in {path}')
    return value


def export_single(args):
    rows = []
    for repeat in range(1, 7):
        panel = replay(args.directory / f'single-{repeat}', 1, repeat)
        for pos, (case, times) in enumerate(panel.items(), 1):
            rows.append([repeat, pos, CASES[case], *times])
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(['repeat', 'case_position', 'workload', *(f'latency_ns_{i:02d}' for i in range(32))])
    writer.writerows(rows)


def export(args):
    rows = []
    expected = {(n, r) for n, count in zip(WORKERS, args.boots_per_width)
                for r in range(1, count+1)}
    for result in sorted(args.directory.glob('r*-*-*/result.json')):
        match = re.fullmatch(r'r(\d+)-(\d{3})-\d+', result.parent.name)
        if not match:
            raise ValueError(f'Unexpected trial directory {result.parent}')
        repeat, n = map(int, match.groups())
        if (n, repeat) not in expected:
            raise ValueError(f'Unexpected or duplicate boot at {n} workers, round {repeat}')
        expected.remove((n, repeat))
        rows.append((n, repeat, replay(result.parent, n)))
    if expected:
        raise ValueError(f'Missing Metis boots {sorted(expected)}')
    writer = csv.writer(sys.stdout, lineterminator='\n')
    writer.writerow(('workers', 'repeat', 'milliseconds'))
    writer.writerows(sorted(rows))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    boot = commands.add_parser('boot')
    boot.add_argument('kernel')
    boot.add_argument('workers', type=int, choices=WORKERS)
    boot.add_argument('output', type=Path)
    boot.add_argument('--qemu', default='qemu-system-x86_64')
    boot.set_defaults(run=trial, repeat=0)
    single = commands.add_parser('single')
    single.add_argument('kernel')
    single.add_argument('repeat', type=int, choices=range(1, 7))
    single.add_argument('output', type=Path)
    single.add_argument('--qemu', default='qemu-system-x86_64')
    single.set_defaults(run=trial, workers=1)
    save_single = commands.add_parser('export-single')
    save_single.add_argument('directory', type=Path)
    save_single.set_defaults(run=export_single)
    save = commands.add_parser('export')
    save.add_argument('directory', type=Path)
    save.add_argument('--boots-per-width', nargs=len(WORKERS), type=int, choices=range(1, 6),
                      default=[5] * len(WORKERS), help='Expected successful boots in increasing worker order')
    save.set_defaults(run=export)
    options = parser.parse_args()
    options.run(options)
