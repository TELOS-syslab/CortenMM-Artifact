#!/usr/bin/env python3
"""Freeze and execute explicit independent-boot RSS ledgers; never retry failures."""
import argparse
import copy
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid
import rss_owned_process as owned
import rss_paper_protocol as rules

read=owned.read
item=owned.item
save=owned.save


def host_preflight(a):
    raw=Path('/proc/meminfo').read_text()
    mem={k:int(v.split()[0])*1024 for k,v in (line.split(':',1)for line in raw.splitlines())}
    cpus=sorted(os.sched_getaffinity(0));api=None;error=None
    try:
        fd=os.open('/dev/kvm',os.O_RDWR)
        try:api=fcntl.ioctl(fd,0xAE00,0)
        finally:os.close(fd)
    except OSError as exception:error=str(exception)
    checks=dict(enough_cpus=len(cpus)>=64,enough_available_memory=mem['MemAvailable']>=128*1024**3,kvm_api12=api==12)
    value=dict(kind='rss_paper_host_preflight',status='passed'if all(checks.values())else'failed',
        prepared_unix=time.time(),host=list(os.uname()),allowed_cpus=cpus,meminfo=mem,raw_meminfo=raw,
        kernel_boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        required_cpus=64,required_memory_bytes=128*1024**3,kvm_api_version=api,kvm_error=error,checks=checks)
    with a.output.open('x')as stream:json.dump(value,stream,indent=2);stream.write('\n')
    return int(value['status']!='passed')


def template(a):
    from rss_execution_context import validate_context
    p=rules.design();p.update(kind='rss_paper_matrix_template',prepared_unix=time.time(),
        helpers=rules.helpers(),source_plan=item(a.source_plan),context=item(a.context),
        inputs={key:item(getattr(a,key))for key in ['kernel','archive','benchmark_disk']},
        qemu=item(a.qemu),host_receipt=item(a.host_receipt),python=item(sys.executable),
        python_executable=str(Path(sys.executable).resolve()))
    p['firmware']=validate_context(read(a.context))['firmware']
    rules.verify_bindings(p,live=True)
    with a.output.open('x')as stream:json.dump(p,stream,indent=2);stream.write('\n')
    return 0


def freeze(a):
    from summarize_rss_paper import verify_matrix
    p=read(a.template);rules.verify_bindings(p,live=True)
    if p['kind']!='rss_paper_matrix_template':raise ValueError('Require prospective template')
    matrix=verify_matrix(a.functional_matrix,purpose='functional')
    if matrix['protocol']!=item(a.template):raise ValueError('Functional matrix belongs to another template')
    review=read(a.review)
    if (review.get('kind')!='rss_paper_functional_review'or review.get('status')!='accepted'or
        review.get('template')!=item(a.template)or review.get('functional_matrix')!=item(a.functional_matrix)):
        raise ValueError('Independent raw functional review must bind this exact template and matrix')
    frozen=copy.deepcopy(p);frozen.update(kind='rss_paper_matrix_protocol',frozen_unix=time.time(),
        template=item(a.template),functional_matrix=item(a.functional_matrix),functional_review=item(a.review),
        functional_identities=matrix['workload_identities'])
    with a.output.open('x')as stream:json.dump(frozen,stream,indent=2);stream.write('\n')
    return 0


def stop_root(proc,output,root):
    proof=dict(root_runtime=root,cooperative_grace_seconds=60)
    if proc.poll()is None:
        if owned.matches(root):os.killpg(root['process_group'],signal.SIGTERM)
    try:proc.wait(timeout=60);proof['root_cooperative_exit']=True
    except subprocess.TimeoutExpired:proof['root_cooperative_exit']=False
    proof['vm_cleanup']=owned.cleanup_vm(output/'guest/vm',root)
    if proc.poll()is None:
        owned.signal_identity(root,signal.SIGKILL);proc.wait(timeout=10)
    proof['root_returncode']=proc.returncode
    return proof


def validate_retained(entry,p,protocol_path,output,purpose,verified=None):
    from summarize_rss_paper import verify_boot
    if entry['status']!='passed'or len(entry['attempts'])!=1:
        raise ValueError('Retained failed/interrupted attempt cannot resume or retry')
    attempt=entry['attempts'][0]
    if (attempt['status']!='passed'or attempt['wrapper_exit_code']!=0 or
        attempt['argv']!=rules.argv(p,entry,output)or attempt['output']!=str(output)or
        Path(attempt['boot']['path']).resolve()!=output/'boot.json'):
        raise ValueError('Retained RSS invocation/status/path differs')
    owned.check_item(attempt['boot'])
    return verify_boot(attempt['boot']['path'],p,protocol_path,entry,purpose,verified)


def run(a):
    a.output=a.output.resolve();a.protocol=a.protocol.resolve()
    a.output.mkdir(parents=True,exist_ok=True);logs=a.output/'invocations';logs.mkdir(exist_ok=True)
    inv=logs/(str(time.time_ns())+'-'+uuid.uuid4().hex[:8]+'.json')
    receipt=dict(kind='rss_paper_matrix_invocation',started_unix=time.time(),status='starting',
        requested_protocol=str(a.protocol),purpose=a.purpose,max_trials=a.max_trials)
    save(inv,receipt);state=None;proc=None;active=None;root=None;output=None;launched=0
    try:
        with(a.output/'.matrix.lock').open('a')as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            p=read(a.protocol);rules.verify_bindings(p,live=True)
            expected_kind='rss_paper_matrix_protocol'if a.purpose=='evaluation'else'rss_paper_matrix_template'
            if p['kind']!=expected_kind:raise ValueError('Wrong RSS protocol stage')
            if a.purpose=='evaluation':
                from summarize_rss_paper import verify_protocol
                verify_protocol(a.protocol)
            receipt['protocol']=item(a.protocol);ledger=a.output/'matrix.json';expected=rules.trials(a.purpose)
            if ledger.exists():
                state=read(ledger)
                if state['kind']!=rules.EVIDENCE_TYPE or state['protocol']!=item(a.protocol)or state['purpose']!=a.purpose or len(state['trials'])!=len(expected)or[
                    {key:row.get(key)for key in trial}for row,trial in zip(state['trials'],expected)]!=expected:
                    raise ValueError('Existing RSS ledger dropped or changed slots/protocol')
            else:state=dict(kind=rules.EVIDENCE_TYPE,purpose=a.purpose,protocol=item(a.protocol),
                started_unix=time.time(),status='running',trials=[dict(**t,status='planned',attempts=[])for t in expected])
            checked=set()
            for trial in state['trials']:
                if trial['status']=='passed':validate_retained(trial,p,a.protocol,a.output/trial['id'],a.purpose,checked)
                elif trial['attempts']:raise ValueError('Retained non-passing attempt prohibits automatic retry')
            save(ledger,state)
            for trial in state['trials']:
                if trial['status']=='passed':continue
                if a.max_trials is not None and launched>=a.max_trials:
                    state.update(status='checkpoint',checkpoint_unix=time.time());save(ledger,state)
                    receipt.update(status='checkpoint',launched_trials=launched,exit_code=3);return 3
                active=trial;output=a.output/trial['id']
                if output.exists():raise ValueError('Unrecorded trial directory exists; preserve for audit')
                command=rules.argv(p,trial,output)
                attempt=dict(status='running',started_unix=time.time(),argv=command,output=str(output))
                trial['attempts'].append(attempt);trial['status']='running';save(ledger,state)
                with(a.output/(trial['id']+'.driver.log')).open('xb')as log:
                    proc=subprocess.Popen(command,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,
                        preexec_fn=owned.child_guard(os.getpid()))
                    root=owned.identity(proc.pid);attempt['runtime_identity']=root;save(ledger,state)
                    attempt['wrapper_exit_code']=proc.wait()
                    attempt['cleanup']=owned.cleanup_vm(output/'guest/vm',root);proc=None
                launched+=1
                if (output/'root-runtime.json').exists()and read(output/'root-runtime.json')!=root:
                    raise ValueError('Runner root identity differs from directly launched child')
                passed=attempt['wrapper_exit_code']==0 and attempt['cleanup'].get('status')=='already_gone'
                boot=dict(kind='rss_paper_boot_receipt',purpose=a.purpose,trial_id=trial['id'],protocol=item(a.protocol),
                    root_runtime=root,argv=command,wrapper_exit_code=attempt['wrapper_exit_code'],
                    cleanup=attempt['cleanup'],started_unix=attempt['started_unix'],ended_unix=time.time(),
                    vm=item(output/'guest/vm/result.json')if(output/'guest/vm/result.json').exists()else None,
                    extraction=item(output/'guest/recovered/extraction.json')if(output/'guest/recovered/extraction.json').exists()else None,
                    status='passed'if passed else'failed')
                save(output/'boot.json',boot);attempt['boot']=item(output/'boot.json')
                attempt.update(status=boot['status'],ended_unix=time.time());trial['status']=boot['status'];save(ledger,state)
                if not passed:raise ValueError('RSS boot failed; preserve all original bytes, no retry')
                validate_retained(trial,p,a.protocol,output,a.purpose,checked)
                active=None;root=None;output=None
            state.update(status='complete',ended_unix=time.time());save(ledger,state)
            receipt.update(status='complete',launched_trials=launched,exit_code=0);return 0
    except BaseException as error:
        receipt.update(status='failed_or_interrupted',error=f'{type(error).__name__}: {error}',exit_code=1)
        if proc is not None and root is not None:
            try:receipt['cleanup']=stop_root(proc,output,root)
            except Exception as cleanup_error:receipt['cleanup_error']=f'{type(cleanup_error).__name__}: {cleanup_error}'
        elif proc is not None:
            proc.terminate()
            try:proc.wait(timeout=60)
            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=10)
        if active is not None:
            active['status']='failed_or_interrupted'
            for attempt in active['attempts']:attempt.update(status='failed_or_interrupted',ended_unix=time.time())
        if state is not None:state['status']='failed_or_interrupted';save(a.output/'matrix.json',state)
        raise
    finally:receipt['ended_unix']=time.time();save(inv,receipt)


def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    h=sub.add_parser('host-preflight');h.add_argument('--output',type=Path,required=True)
    t=sub.add_parser('template')
    for name in ['source-plan','context','host-receipt','kernel','archive','benchmark-disk','qemu','output']:
        t.add_argument('--'+name,type=Path,required=True)
    f=sub.add_parser('freeze')
    for name in ['template','functional-matrix','review','output']:f.add_argument('--'+name,type=Path,required=True)
    r=sub.add_parser('run');r.add_argument('--protocol',type=Path,required=True);r.add_argument('--output',type=Path,required=True)
    r.add_argument('--purpose',choices=['functional','evaluation'],required=True);r.add_argument('--max-trials',type=int)
    a=p.parse_args()
    if getattr(a,'max_trials',None)is not None and a.max_trials<0:p.error('--max-trials must be nonnegative')
    return dict(zip(['host-preflight','template','freeze','run'],[host_preflight,template,freeze,run]))[a.action](a)


if __name__=='__main__':
    def interrupted(signum,frame):
        signal.signal(signal.SIGTERM,signal.SIG_IGN);signal.signal(signal.SIGINT,signal.SIG_IGN)
        raise KeyboardInterrupt('RSS matrix interrupted')
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    raise SystemExit(main())
