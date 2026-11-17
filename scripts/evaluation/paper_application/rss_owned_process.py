"""Linux PID/start/session ownership and pidfd cleanup for opt-in RSS VMs."""
import ctypes
import json
import os
from pathlib import Path
import selectors
import signal
import time

def read(path):
    return json.loads(Path(path).read_text())

def save(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)

def item(path):
    path = Path(path).resolve(strict=True)
    return dict(path=str(path), bytes=path.stat().st_size)

def check_item(value):
    if set(value)=={'path'}:
        if not Path(value['path']).is_file():
            raise ValueError('Missing read-only source helper: '+value['path'])
    elif item(value['path'])!=value:
        raise ValueError('Owned input metadata changed: '+value['path'])

def identity(pid):
    fields = (Path('/proc') / str(pid) / 'stat').read_text().rsplit(') ', 1)[1].split()
    return dict(pid=pid, start_ticks=int(fields[19]), parent_pid=int(fields[1]), process_group=int(fields[2]), session=int(fields[3]), kernel_boot_id=(Path('/host-boot-id') if Path('/host-boot-id').exists() else Path('/host-boot-id')).read_text().strip())

def ancestry(pid):
    rows = []
    seen = set()
    while pid > 0 and pid not in seen:
        seen.add(pid)
        row = identity(pid)
        rows.append(row)
        pid = row['parent_pid']
    return rows

def validate_lineage(root, rows):
    if root not in rows:
        raise ValueError('RSS VM wrapper is outside the directly owned root lineage')
    if any((a['parent_pid'] != b['pid'] or a['kernel_boot_id'] != b['kernel_boot_id'] for a, b in zip(rows, rows[1:]))):
        raise ValueError('RSS recorded ancestry chain is not contiguous')

def matches(expected):
    try:
        actual = identity(expected['pid'])
    except (FileNotFoundError, ProcessLookupError):
        return False
    for key in ['pid', 'start_ticks', 'process_group', 'session', 'kernel_boot_id']:
        if actual[key] != expected[key]:
            raise ValueError('PID/start/session identity changed; refuse signal')
    return True

def wait_identity(expected, seconds):
    if not matches(expected):
        return True
    try:
        fd = os.pidfd_open(expected['pid'])
    except ProcessLookupError:
        return True
    try:
        if not matches(expected):
            return True
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            return bool(selector.select(seconds))
    finally:
        os.close(fd)

def signal_identity(expected, signum):
    if not matches(expected):
        return False
    try:
        fd = os.pidfd_open(expected['pid'])
    except ProcessLookupError:
        return False
    try:
        if not matches(expected):
            return False
        signal.pidfd_send_signal(fd, signum)
        return True
    except ProcessLookupError:
        return False
    finally:
        os.close(fd)

def child_guard(parent):

    def guard():
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(1, signal.SIGKILL, 0, 0, 0):
            os._exit(127)
        if os.getppid() != parent:
            os.kill(os.getpid(), signal.SIGKILL)
    return guard

def capture_launch(proc, expected_qemu, root, wrapper):
    row = identity(proc.pid)
    chain = ancestry(wrapper['pid'])
    validate_lineage(root, chain)
    if row['parent_pid'] != wrapper['pid'] or row['process_group'] != proc.pid or row['session'] != proc.pid:
        raise ValueError('VM launcher ownership/session failed')
    executable = (Path('/proc') / str(proc.pid) / 'exe').resolve(strict=True)
    return dict(kind='owned_linux_rss_vm_launch', identity=row, root_runtime=root, vm_runtime=wrapper, lineage=chain, expected_qemu=item(expected_qemu), initial_executable=item(executable), parent_death_signal='SIGKILL', recorded_monotonic_ns=time.monotonic_ns())

def verify_qemu(owner):
    row = owner['identity']
    if not matches(row):
        raise ValueError('Owned VM exited before workload')
    actual = (Path('/proc') / str(row['pid']) / 'exe').resolve(strict=True)
    if actual != Path(owner['expected_qemu']['path']):
        raise ValueError('Launcher did not exec the bound QEMU')
    check_item(owner['expected_qemu'])

def cleanup_vm(directory, root):
    directory = Path(directory)
    runtime_file = directory / 'runtime-owner.json'
    launch_file = directory / 'launch-owner.json'
    proof = dict(status='no_vm_started')
    if runtime_file.exists():
        wrapper = read(runtime_file)
        validate_lineage(root, wrapper['lineage'])
        if wrapper['root_runtime'] != root or wrapper['identity'] != wrapper['lineage'][0]:
            raise ValueError('Foreign RSS runtime owner receipt')
        proof['runtime_owner'] = item(runtime_file)
        proof['cooperative_grace_seconds'] = 60
        proof['cooperative_exit'] = wait_identity(wrapper['identity'], 60)
    if launch_file.exists():
        launch = read(launch_file)
        validate_lineage(root, launch['lineage'])
        target = launch['identity']
        if launch['root_runtime'] != root or launch['vm_runtime'] != launch['lineage'][0] or target['parent_pid'] != launch['vm_runtime']['pid'] or (target['pid'] != target['process_group']) or (target['pid'] != target['session']) or (target['kernel_boot_id'] != root['kernel_boot_id']):
            raise ValueError('Foreign RSS VM launch receipt')
        proof['launch_owner'] = item(launch_file)
        target = launch['identity']
        if matches(target):
            signal_identity(target, signal.SIGTERM)
            if not wait_identity(target, 15):
                signal_identity(target, signal.SIGKILL)
                if not wait_identity(target, 10):
                    raise RuntimeError('Owned RSS VM survived verified cleanup')
            proof['status'] = 'verified_fallback_stopped'
        else:
            proof['status'] = 'already_gone'
    if runtime_file.exists() and (not proof.get('cooperative_exit')):
        target = read(runtime_file)['identity']
        signal_identity(target, signal.SIGKILL)
        if not wait_identity(target, 10):
            raise RuntimeError('Owned RSS VM runtime did not exit')
    return proof
