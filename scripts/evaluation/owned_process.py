#!/usr/bin/env python3
"""Linux process ownership and parent-death cleanup for direct evaluation guests.

PID identity is checked before and after pidfd_open. No process-name matching,
global kills, ancestor traversal or signaling of unrecorded processes is used.
"""
import ctypes
import os
from pathlib import Path
import selectors
import signal


def identity(pid):
    fields = (Path('/proc')/str(pid)/'stat').read_text().rsplit(') ',1)[1].split()
    return {'pid':pid,'parent_pid':int(fields[1]),'process_group':int(fields[2]),'session':int(fields[3]),
            'start_ticks':int(fields[19]), 'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'executable':str((Path('/proc')/str(pid)/'exe').resolve(strict=True))}


def parent_death_guard(parent_pid):
    def install():
        libc = ctypes.CDLL(None,use_errno=True)
        if libc.prctl(1,signal.SIGKILL,0,0,0) != 0: os._exit(127)
        # Close the fork/prctl race if the parent died before installation.
        if os.getppid() != parent_pid: os.kill(os.getpid(),signal.SIGKILL)
    return install


def owned(proc, executable, wrapper):
    result = identity(proc.pid)
    if (result['process_group'] != proc.pid or result['session'] != proc.pid or
            result['parent_pid'] != wrapper['pid'] or result['executable'] != str(Path(executable).resolve(strict=True))):
        raise ValueError('Direct process executable/parent/session ownership differs')
    if identity(wrapper['pid']) != wrapper: raise ValueError('Wrapper identity changed before owner record')
    owner={'kind':'owned_direct_process','process':result,'wrapper':wrapper,'parent_death_signal':signal.SIGKILL.value}
    validate_owner(owner)
    return owner


def validate_owner(owner):
    if owner['kind'] != 'owned_direct_process' or owner['parent_death_signal'] != signal.SIGKILL.value:
        raise ValueError('Invalid owned process receipt')
    for identity_row in (owner['process'],owner['wrapper']):
        if (any(type(identity_row[key]) is not int or identity_row[key] <= 0 for key in
                ('pid','parent_pid','process_group','session','start_ticks')) or
                not identity_row['boot_id'] or not Path(identity_row['executable']).is_absolute()):
            raise ValueError('Incomplete owned PID/start/session/executable identity')
    child,wrapper=owner['process'],owner['wrapper']
    if child['parent_pid'] != wrapper['pid'] or child['boot_id'] != wrapper['boot_id'] or child['pid'] != child['process_group'] or child['pid'] != child['session']:
        raise ValueError('Process is not its wrapper\'s direct exclusive-session child')


def matches(owner):
    validate_owner(owner)
    expected = owner['process']
    try: actual = identity(expected['pid'])
    except (FileNotFoundError, ProcessLookupError): return False
    # Reparenting after wrapper death is expected. PID/start/boot/executable and
    # the originally exclusive session/group still identify this same process.
    if any(actual[key] != expected[key] for key in expected if key != 'parent_pid'):
        raise ValueError('PID/start/executable/session ownership changed; refuse signal')
    return True


def terminate(owner, grace=10):
    """Signal only the verified process through a stable pidfd; bound all waits."""
    if not matches(owner): return {'status':'already_gone'}
    try: descriptor = os.pidfd_open(owner['process']['pid'])
    except ProcessLookupError: return {'status':'already_gone'}
    try:
        if not matches(owner): return {'status':'already_gone'}
        with selectors.DefaultSelector() as waiter:
            waiter.register(descriptor,selectors.EVENT_READ)
            for signum in (signal.SIGTERM,signal.SIGKILL):
                try: signal.pidfd_send_signal(descriptor,signum)
                except ProcessLookupError: return {'status':'already_gone'}
                if waiter.select(grace): return {'status':'owned_stopped','signal':signum.value}
        raise RuntimeError('Verified owned process did not terminate within cleanup bounds')
    finally: os.close(descriptor)


def cleanup_file(path, wrapper, grace=10):
    import json
    path=Path(path)
    if not path.exists(): return {'status':'no_owner_receipt; parent-death guard remains required'}
    owner=json.loads(path.read_text())
    if owner['wrapper'] != wrapper: raise ValueError('Owner receipt belongs to another wrapper')
    return terminate(owner,grace)
