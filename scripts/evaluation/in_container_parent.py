#!/usr/bin/env python3
"""Persistent in-namespace parent for controllers entered through podman exec.

The entry process may have PPID 0 when crun is outside its PID namespace. Only
this launcher's observation permits that value. Its direct child has a positive
parent and a new session; frozen controller/native ownership rules stay intact.
No shell, module import redirection, retries or evaluation admission is provided.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import sys
import time


class LaunchError(Exception):pass


def require(condition,message):
    if not condition:raise LaunchError(message)


def binding(path):
    path=Path(path).resolve(strict=True)
    with path.open('rb')as stream:digest=hashlib.file_digest(stream,'sha256').hexdigest()
    return dict(path=str(path),bytes=path.stat().st_size,sha256=digest)


def identity(pid):
    fields=Path(f'/proc/{pid}/stat').read_text().rsplit(') ',1)[1].split()
    return dict(pid=pid,parent_pid=int(fields[1]),process_group=int(fields[2]),session=int(fields[3]),
        start_ticks=int(fields[19]),boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        executable=str(Path(f'/proc/{pid}/exe').resolve(strict=True)))


def validate_launcher(row):
    require(all(type(row[key])is int and row[key]>0 for key in ['pid','process_group','session','start_ticks']),
        'Incomplete launcher PID/start/session identity')
    require(type(row['parent_pid'])is int and row['parent_pid']>=0 and row['boot_id']and
        Path(row['executable']).is_absolute(),'Invalid launcher parent/boot/executable observation')


def validate_child(child,parent,executable=None):
    validate_launcher(parent)
    require(all(type(child[key])is int and child[key]>0 for key in ['pid','parent_pid','process_group','session','start_ticks'])and
        child['boot_id']==parent['boot_id']and child['parent_pid']==parent['pid']and
        child['process_group']==child['pid']==child['session']and Path(child['executable']).is_absolute(),
        'Child is not the launcher\'s positive-parent exclusive-session process')
    if executable is not None:require(child['executable']==executable,'Actual child executable differs from literal argv program')


def same_child(actual,expected):
    # Reparenting is permitted only for the eventual parent-death observation;
    # live forwarding below also requires the original direct parent to remain.
    return actual==expected


def parent_death_guard(parent_pid):
    def install():
        libc=ctypes.CDLL(None,use_errno=True)
        if libc.prctl(1,signal.SIGKILL,0,0,0)!=0:os._exit(127)
        if os.getppid()!=parent_pid:os.kill(os.getpid(),signal.SIGKILL)
    return install


def executable_path(name):
    path=shutil.which(name)
    require(path is not None,'Command executable is unavailable: '+name)
    return str(Path(path).resolve(strict=True))


def save(path,row,fresh=False):
    path=Path(path)
    if fresh:
        with path.open('x')as stream:json.dump(row,stream,indent=2);stream.write('\n')
    else:
        temporary=path.with_name(path.name+'.'+str(os.getpid())+'.tmp')
        with temporary.open('x')as stream:json.dump(row,stream,indent=2);stream.write('\n')
        temporary.replace(path)


def shell_status(returncode):return returncode if returncode>=0 else 128-returncode


def forward(descriptor,child,parent,signum):
    require(identity(parent['pid'])==parent,'Launcher identity changed before signal forwarding')
    actual=identity(child['pid']);validate_child(actual,parent)
    require(same_child(actual,child),'Child PID/start/executable/session changed; refuse signal')
    try:signal.pidfd_send_signal(descriptor,signum)
    except ProcessLookupError:return False
    return True


def capture_child(proc,parent,executable):
    """Bind a live direct child, or explicitly reap an already terminal child.

    Own-Popen wait does not signal or restart a command. If a child completes
    before /proc/exe can be read, its exact return status is retained without a
    live-identity/ownership claim. A still-live capture failure is fatal; exit of
    this parent activates the installed SIGKILL parent-death guard.
    """
    started=time.monotonic()
    try:
        child=identity(proc.pid);validate_child(child,parent)
        descriptor=os.pidfd_open(proc.pid)
        try:
            require(identity(parent['pid'])==parent and identity(proc.pid)==child,
                'Direct child identity changed around pidfd_open')
            return dict(status='live_identity_verified',identity=child,expected_executable=executable,
                executable_matches=(child['executable']==executable)),descriptor,None
        except BaseException:
            os.close(descriptor);raise
    except (FileNotFoundError,ProcessLookupError)as error:
        try:code=proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            raise LaunchError('Still-live child has no complete identity; parent-death guard will stop it')from error
        return dict(status='completed_before_full_identity',pid=proc.pid,expected_executable=executable,
            qualification='Only the terminal status of this direct Popen child is proved; no live executable/start/session claim and no signal was made.',
            bounded_wait_seconds=1,waited_seconds=time.monotonic()-started),None,code


def launch(argv,receipt,grace_seconds=120):
    require(argv,'Provide a literal executable argv after --')
    require(type(grace_seconds)in [int,float]and 0<grace_seconds<=300,'Grace must be positive and at most300seconds')
    receipt=Path(receipt).absolute()
    require(receipt.parent.is_dir(),'Receipt parent directory must already exist')
    require(not receipt.exists()and not receipt.is_symlink(),'Refuse to replace an existing launch receipt')
    executable=executable_path(argv[0]);parent=identity(os.getpid());validate_launcher(parent)
    record=dict(kind='in_container_parent_launch',schema_version=1,status='preparing',started_unix_ns=time.time_ns(),
        launcher=parent,launcher_parent_zero_allowed_only_as_entry_context=True,argv=list(argv),
        cwd=str(Path.cwd()),helper=binding(__file__),launcher_interpreter=binding(sys.executable),
        command_executable=binding(executable),parent_death_signal=signal.SIGKILL.value,
        interruption_grace_seconds=grace_seconds,received_signals=[],forwarded_signals=[],
        evaluation_admission=False,qualifications=[
            'This is an operational launch receipt, not a native owned-process receipt, functional gate or performance admission.',
            'Only the entry launcher permits PPID0. An actually captured child retains positive direct parent/exclusive session identity.',
            'Native controller arguments, frozen helpers, timers and its direct parent authority for native children are unchanged.'])
    save(receipt,record,fresh=True)
    pending=[];previous={};proc=None;descriptor=None;child=None;code=None;signal_deadline=None
    def interrupted(signum,frame):pending.append((signum,time.time_ns()))
    try:
        for signum in [signal.SIGINT,signal.SIGTERM]:previous[signum]=signal.signal(signum,interrupted)
        proc=subprocess.Popen(argv,start_new_session=True,preexec_fn=parent_death_guard(parent['pid']))
        record['popen_pid']=proc.pid;record['spawned_unix_ns']=time.time_ns()
        child_proof,descriptor,code=capture_child(proc,parent,executable);record['child']=child_proof
        if code is None:
            child=child_proof['identity'];record['status']='running';save(receipt,record)
            require(child_proof['executable_matches'],'Child executable changed before its launch proof')
            with selectors.DefaultSelector()as waiter:
                waiter.register(descriptor,selectors.EVENT_READ)
                while code is None:
                    while pending:
                        signum,received=pending.pop(0);record['received_signals'].append(dict(signal=signum,received_unix_ns=received))
                        try:sent=forward(descriptor,child,parent,signum)
                        except (FileNotFoundError,ProcessLookupError):sent=False
                        record['forwarded_signals'].append(dict(signal=signum,sent=sent,forwarded_unix_ns=time.time_ns()))
                        if signal_deadline is None:signal_deadline=time.monotonic()+grace_seconds
                        save(receipt,record)
                    if signal_deadline is not None and time.monotonic()>=signal_deadline:
                        try:sent=forward(descriptor,child,parent,signal.SIGKILL)
                        except (FileNotFoundError,ProcessLookupError):sent=False
                        record['forced_cleanup']=dict(signal=signal.SIGKILL.value,sent=sent,unix_ns=time.time_ns())
                        save(receipt,record)
                        # A pidfd targets exactly the bound child; parent-death
                        # guards on its own children remain the frozen contract.
                        code=proc.wait(timeout=10);break
                    if waiter.select(.1):code=proc.wait(timeout=1)
        if code is None:code=proc.wait(timeout=1)
        record.update(status='completed',child_returncode=code,launcher_exitcode=shell_status(code))
        return shell_status(code)
    except BaseException as error:
        record.update(status='failed',error=type(error).__name__+': '+str(error))
        if proc is not None:
            if descriptor is not None and child is not None:
                try:
                    sent=forward(descriptor,child,parent,signal.SIGKILL)
                    record['failure_cleanup']=dict(signal=signal.SIGKILL.value,sent=sent,unix_ns=time.time_ns())
                    record['child_returncode']=proc.wait(timeout=10)
                except (FileNotFoundError,ProcessLookupError):record['child_returncode']=proc.wait(timeout=1)
                except BaseException as cleanup:record['cleanup_error']=type(cleanup).__name__+': '+str(cleanup)
            else:
                # No unproved PID/session is signaled. A completed Popen child
                # may be reaped; otherwise launcher exit triggers PR_SET_PDEATHSIG.
                try:record['child_returncode']=proc.wait(timeout=.1)
                except subprocess.TimeoutExpired:record['failure_cleanup']='No live identity; installed parent-death SIGKILL applies on launcher exit.'
        record['launcher_exitcode']=2
        return 2
    finally:
        if descriptor is not None:os.close(descriptor)
        while pending:
            signum,received=pending.pop(0)
            record['received_signals'].append(dict(signal=signum,received_unix_ns=received))
            record.setdefault('unforwarded_signals',[]).append(dict(signal=signum,
                reason='Child was terminal or lacked a proved live identity before forwarding.'))
        for signum,handler in previous.items():signal.signal(signum,handler)
        record['ended_unix_ns']=time.time_ns();save(receipt,record)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--grace-seconds',type=float,default=120)
    parser.add_argument('argv',nargs=argparse.REMAINDER);args=parser.parse_args()
    argv=args.argv[1:]if args.argv[:1]==['--']else args.argv
    try:return launch(argv,args.receipt,args.grace_seconds)
    except (LaunchError,OSError)as error:
        print('in_container_parent: '+str(error),file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
