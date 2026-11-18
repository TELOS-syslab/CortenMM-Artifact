#!/usr/bin/env python3
"""One owned application guest from immutable canonical products; no build.

This does not build an ISO or change an input. Evaluation requires a live outer
invocation authority; functional guests use the same authority and clock rules.
"""
import argparse
import errno
import json
import os
from pathlib import Path
import pty
import re
import selectors
import shlex
import signal
import socket
import subprocess
import sys
import time
import uuid
import owned_process

import application_protocol as rules
import rss_execution_context as context
import application_cgroup as cgroup

item, check, require, read = rules.item, rules.check, rules.require, rules.read


def handle_serial_eof(selector, descriptor, phase):
    """Shutdown may close its PTY before natural process exit; keep deadline."""
    if phase != 'shutdown':
        raise RuntimeError('Guest serial closed while VM alive')
    # EOF is permanent. Stop polling the closed PTY, then let the existing
    # loop enforce its unchanged shutdown deadline and actual natural status.
    selector.unregister(descriptor)


def save(path, value):
    temporary = path.with_name(path.name+'.tmp')
    temporary.write_text(json.dumps(value, indent=2)+'\n'); temporary.replace(path)


def rc_marker(raw, token):
    values = re.findall(rb'(?m)^'+token.encode()+rb':(\d+)\r*\n', raw)
    prefixes=re.findall(rb'(?m)^'+token.encode(), raw)
    require(len(values) == len(prefixes) == 1, 'Missing/duplicate/malformed command return marker')
    return int(values[0])


def qmp_setup(path, proc, job, host, output, owner):
    journal = []
    deadline = time.monotonic()+30
    while not path.exists():
        require(proc.poll() is None and time.monotonic() < deadline, 'QMP startup exited/timed out')
        time.sleep(.05)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10); sock.connect(str(path))
        with sock.makefile('rwb') as stream:
            greeting = json.loads(stream.readline()); require('QMP' in greeting, 'Missing QMP greeting')
            journal.append({'greeting': greeting})
            def command(name, arguments=None):
                request = {'execute': name, 'id': len(journal)}
                if arguments is not None: request['arguments'] = arguments
                stream.write(json.dumps(request).encode()+b'\n'); stream.flush()
                row = {'request': request, 'replies': []}; journal.append(row)
                save(output/'qmp.json', journal)
                while True:
                    line = stream.readline(); require(line, 'QMP closed before response')
                    reply = json.loads(line); row['replies'].append(reply); save(output/'qmp.json', journal)
                    if 'event' in reply: continue
                    require(reply.get('id') == request['id'] and 'return' in reply, 'QMP error or reply identity differs')
                    return reply['return']
            command('qmp_capabilities')
            require(command('query-status')['status'] == 'prelaunch', 'Guest was not stopped before realization checks')
            record = {'kvm': command('query-kvm'), 'memory': command('query-memory-size-summary'), 'vcpus': [],
                      'owned_qemu_pid':proc.pid, 'all_vcpu_tids_owned':True}
            require(owned_process.matches(owner), 'Owned QEMU disappeared before realization')
            cpus = sorted(command('query-cpus-fast'), key=lambda row: row['cpu-index'])
            require(len(cpus) == job['guest_cpus'], 'Actual QMP CPU count differs')
            available = os.sched_getaffinity(0)
            for cpu, host_cpu in zip(cpus, host['allowed_cpus']):
                tid = cpu['thread-id']
                require(Path(f'/proc/{proc.pid}/task/{tid}').exists() and host_cpu in available, 'vCPU TID ownership/cpuset differs')
                frequency = command('qom-get', {'path': cpu['qom-path'], 'property': 'tsc-frequency'})
                os.sched_setaffinity(tid, {host_cpu})
                record['vcpus'].append({'vcpu': cpu, 'host_cpu': host_cpu, 'actual_tsc_hz': frequency,
                                       'verified_affinity': sorted(os.sched_getaffinity(tid))})
            rules.validate_qmp(record, job, host)
            require(owned_process.matches(owner), 'Owned QEMU disappeared before cont')
            command('cont')
            return record


def validate_qmp_journal(journal, actual):
    require(journal and 'QMP' in journal[0]['greeting'], 'Missing raw QMP greeting')
    commands = []
    for row in journal[1:]:
        request = row['request']; replies = [reply for reply in row['replies'] if 'event' not in reply]
        require(len(replies) == 1 and replies[0].get('id') == request['id'] and 'return' in replies[0], 'Raw QMP reply incomplete/error')
        commands.append((request['execute'], request.get('arguments'), replies[0]['return']))
    expected = ['qmp_capabilities','query-status','query-kvm','query-memory-size-summary','query-cpus-fast']
    expected += ['qom-get']*len(actual['vcpus'])+['cont']
    require([row[0] for row in commands] == expected and commands[1][2]['status'] == 'prelaunch', 'Raw QMP control/order differs')
    require(commands[2][2] == actual['kvm'] and commands[3][2] == actual['memory'], 'QMP realized device receipt mismatch')
    require(sorted(commands[4][2], key=lambda row: row['cpu-index']) == [row['vcpu'] for row in actual['vcpus']], 'QMP CPU receipt mismatch')
    for raw, row in zip(commands[5:-1], actual['vcpus']):
        require(raw[1] == {'path': row['vcpu']['qom-path'], 'property': 'tsc-frequency'} and raw[2] == row['actual_tsc_hz'], 'QMP frequency receipt mismatch')


def authority_review(bound, protocol_bound, job, purpose, output, live=False):
    check(bound); authority = read(bound['path'])
    require(authority['kind'] == 'application_invocation_authority' and authority['protocol'] == protocol_bound and
            authority['purpose'] == purpose and authority['selected_inputs_verified_at_start'] is True, 'Invalid invocation authority')
    require(len(authority['job_ids']) == len(set(authority['job_ids'])) and job['id'] in authority['job_ids'], 'Job not uniquely authorized')
    require(Path(output).resolve() == Path(authority['output_root'])/'jobs'/job['id']/'attempt-0001', 'Native output escapes owned job')
    if live:
        require(authority['parent_pid'] == os.getppid(), 'Authority is not live parent')
        ticks = Path(f"/proc/{os.getppid()}/stat").read_text().rsplit(') ',1)[1].split()[19]
        require(ticks == authority['parent_start_ticks'], 'Outer parent identity changed')
    return authority


def capture_context(protocol):
    proof=context.capture(protocol['execution_context']['path'])
    proof['application_pid1_start_ticks']=int(Path('/proc/1/stat').read_text().rsplit(') ',1)[1].split()[19])
    require(proof['application_pid1_start_ticks']==protocol['runtime_pid1_start_ticks'],'Actual runtime PID1 session changed')
    proof['application_cgroup']=cgroup.capture(read(protocol['host_receipt']['path']))
    require(proof['application_cgroup']==protocol['runtime_cgroup_limits'],'Inherited limits changed from frozen template')
    return proof



def selected_bindings(protocol, job, protocol_bound):
    build=protocol['builds'][job['system']]
    boot=build['kernel'] if job['system']=='linux' else build['products']['iso']
    boot={key:value for key,value in boot.items() if key!='original_build_path'}
    return {'protocol':protocol_bound,'boot_product':boot,'firmware':protocol['runtime']['bios_linux'if job['system']=='linux'else'bios_corten'],'interpreter':protocol['interpreter'],**protocol['helpers']}


def qemu_argv(protocol, job, socket_path):
    rt=protocol['runtime']
    cpu_model=rules.CPU_MODEL+',-pcid' if job['system']=='linux' else rules.CPU_MODEL
    argv=[rt['qemu']['path'],'-enable-kvm','-S','-no-reboot','-cpu',cpu_model,
        '-machine','q35,kernel-irqchip=split','-smp',f"{job['guest_cpus']},sockets=1,cores={job['guest_cpus']},threads=1",
        '-m',str(job['memory_gib'])+'G','-display','none','-serial','stdio','-monitor','none','-nic','none',
        '-qmp',f'unix:{socket_path},server=on,wait=off','-device','isa-debug-exit,iobase=0xf4,iosize=0x04',
        '-L',protocol['qemu_data_dir'],'-bios',rt['bios_linux'if job['system']=='linux'else'bios_corten']['path']]
    if job['system']=='linux':
        argv+=['-kernel',protocol['builds']['linux']['kernel']['path'],'-initrd',rt['initramfs']['path'],
            '-append','console=ttyS0 rdinit=/usr/bin/busybox quiet mitigations=off hugepages=0 transparent_hugepage=never SHELL=/bin/sh LOGNAME=root HOME=/ USER=root PATH=/bin:/benchmark -- sh -l']
        roles=('benchmark_disk',)
    else:
        argv+=['-cdrom',protocol['builds'][job['system']]['products']['iso']['path']]
        roles=('ext2','exfat','benchmark_disk')
    for i,role in enumerate(roles):
        path=rt[role]['path'];require(',' not in path and '\n' not in path,'Unsupported drive path')
        device=(f'virtio-blk-pci,bus=pcie.0,addr=0x6,drive=x{i},serial=vbench_data,disable-legacy=on,disable-modern=off,queue-size=64,num-queues=1,config-wce=off,request-merging=off,write-cache=off,backend_defaults=off,discard=off,event_idx=off,indirect_desc=off,ioeventfd=off,queue_reset=off'
                if job['system']=='linux' else f'virtio-blk-pci,drive=x{i},disable-legacy=on,disable-modern=off,num-queues=1')
        argv+=['-drive',f'if=none,format=raw,id=x{i},file={path},snapshot=on','-device',device]
    return argv


def clock_command(protocol,job,nonce,phase):
    code=rules.clock_code(protocol,job,nonce,phase)
    # Keep stdin on the tty so the host can acknowledge the fully received
    # metadata before this child starts its independent clock interval.
    # Keep the status command in this same shell list, so it is parsed before
    # Python reads the tty rather than becoming the child's queued input.
    return "python3 -c "+shlex.quote(code)+"; printf '\\nAPP_CLOCK_RC_"+nonce+"_"+phase+":%s\\n' \"$?\"\n"


def arm_clock(master, raw, journal, result, nonce, phase):
    handshakes=result.setdefault('clock_handshakes',{})
    if phase in handshakes:
        return False
    found=list(re.finditer(rb'(?m)^APP_CLOCK_READY_'+nonce.encode()+b'_'+phase.encode()+rb'\r*\n',raw))
    if not found:
        return False
    require(len(found)==1,'Repeated clock READY marker')
    ready=found[0]
    received=next(row['monotonic_ns']for row in journal if row['offset']<ready.end()<=row['offset']+row['bytes'])
    token='APP_CLOCK_GO_'+nonce+'_'+phase+'\n'
    sent=time.monotonic_ns()
    count=os.write(master,token.encode())
    require(count==len(token.encode()),'Partial clock GO write')
    handshakes[phase]=dict(ready_serial_end=ready.end(),ready_received_monotonic_ns=received,
        go_sent_monotonic_ns=sent,go_token=token,go_written_bytes=count)
    return True


def validate_clock_handshakes(raw,journal,nonce,handshakes):
    require(set(handshakes)=={'pre','post'},'Missing clock handshake')
    for phase,row in handshakes.items():
        suffix=nonce.encode()+b'_'+phase.encode()
        ready=list(re.finditer(rb'(?m)^APP_CLOCK_READY_'+suffix+rb'\r*\n',raw))
        start=list(re.finditer(rb'(?m)^APP_CLOCK_START_'+suffix+rb'\r*\n',raw))
        require(len(ready)==len(start)==1,'Missing/duplicate READY/START marker')
        def arrived(end):
            return next(event['monotonic_ns']for event in journal if event['offset']<end<=event['offset']+event['bytes'])
        token='APP_CLOCK_GO_'+nonce+'_'+phase+'\n'
        require(row['ready_serial_end']==ready[0].end()and row['ready_received_monotonic_ns']==arrived(ready[0].end()),'Clock READY receipt differs')
        require(row['go_token']==token and row['go_written_bytes']==len(token.encode()),'Clock GO bytes differ')
        require(ready[0].end()<=start[0].start()and arrived(ready[0].end())<=row['go_sent_monotonic_ns']<=arrived(start[0].end()),'Clock GO was not sent after metadata reception and before START')


def validate_result(result, protocol, job, purpose, protocol_bound):
    definition = next(row for row in (protocol['gate_jobs'] if purpose == 'functional' else protocol['trials']) if row['id'] == job['id'])
    require(result['kind'] == 'application_native_result' and result['status'] == 'passed' and result['purpose'] == purpose,
            'Native guest did not pass')
    require(result['protocol'] == protocol_bound and result['job'] == definition, 'Native protocol/job identity differs')
    require(result['clock_code_bytes'] == protocol['clock_code_bytes'] and result['source_build'] == protocol['builds'][job['system']]['receipt'], 'Source build/clock code identity differs')
    host = read(protocol['host_receipt']['path'])
    require(result['boot_id'] == host['boot_id'], 'Native physical host boot differs')
    authority_review(result['authority'], protocol_bound, job, purpose, result['output'])
    expected_selected = selected_bindings(protocol, job, protocol_bound)
    require(result['selected_before'] == expected_selected == result['selected_after'], 'Selected input pre/post identities differ')
    for bound in expected_selected.values(): check(bound)
    require(set(result['bindings']) == {'serial','journal','qmp','stderr','owner'}, 'Raw receipt scope differs')
    for key, bound in result['bindings'].items():
        require(Path(bound['path']).parent == Path(result['output']), 'Raw receipt escaped trial directory'); check(bound)
    raw = Path(result['bindings']['serial']['path']).read_bytes()
    journal = read(result['bindings']['journal']['path'])
    require(result['clock'] == {phase:rules.clock_review(raw,journal,result['nonce'],phase,protocol,job['actual_workers']) for phase in ['pre','post']}, 'Raw clock receipt differs')
    validate_clock_handshakes(raw,journal,result['nonce'],result['clock_handshakes'])
    require(all(rc_marker(raw,'APP_CLOCK_RC_'+result['nonce']+'_'+phase)==result['clock_exit_codes'][phase]==0 for phase in ['pre','post']), 'Clock command failed')
    start,end=result['workload_byte_range']
    require(type(start)is int and type(end)is int and 0<=start<end<=len(raw),'Invalid ROI range')
    pre=re.search(rb'(?m)^APP_CLOCK_RC_'+result['nonce'].encode()+rb'_pre:0\r*\n',raw)
    native=re.search(rb'(?m)^APP_NATIVE_RC_'+result['nonce'].encode()+rb':0\r*\n',raw)
    post=re.search(rb'(?m)^APP_INPUTS_'+result['nonce'].encode()+rb'_post ',raw)
    require(pre and native and post and start==pre.end() and end==native.end() and end<=post.start(),'Native ROI/clock order differs')
    metric=rules.native_metrics(raw[start:end].decode(errors='replace'),job)
    require(result['native_metric']==metric and rc_marker(raw,'APP_NATIVE_RC_'+result['nonce'])==result['guest_exit_code']==0,'Native result/return differs')
    for phase in ['before','after']:
        saved=dict(result['execution_context'][phase]);require(saved.pop('application_pid1_start_ticks')==protocol['runtime_pid1_start_ticks'],'Saved PID1 session differs')
        limits=saved.pop('application_cgroup');cgroup.validate(limits,host);require(limits==protocol['runtime_cgroup_limits'],'Saved inherited limits differ from template');context.verify_saved(saved,protocol['execution_context'])
    before=dict(result['execution_context']['before']);after=dict(result['execution_context']['after'])
    # Both full raw PID1 stats were independently joined to the actual immutable
    # namespace/start-time facts above. CPU counters are allowed to advance.
    before.pop('pid1_stat_raw');after.pop('pid1_stat_raw')
    require(before==after,'Actual runtime identity/configuration changed')
    expected_blocks=5 if job['family']=='jvm' else 1
    require(len(re.findall(rb'(?m)^\*\*\*TEST_START\*\*\*',raw))==expected_blocks,'Native result outside ROI')
    require(not rules.FAILURE.search(raw.decode(errors='replace')), 'Failure outside workload stream')
    require(result['vm_exit_code'] in (0,33) and result['clean_guest_shutdown'] is True and
            not Path(result['bindings']['stderr']['path']).read_bytes(), 'Native VM did not exit cleanly')
    rules.validate_qmp(result['actual_qmp'], job, host)
    owner=read(result['bindings']['owner']['path'])
    owned_process.validate_owner(owner)
    require(owner['kind']=='owned_direct_process' and owner['wrapper']==result['wrapper_identity'] and
            owner['process']['pid']==result['owned_qemu_pid'] and owner['parent_death_signal']==signal.SIGKILL.value and
            owner['process']['parent_pid']==result['wrapper_identity']['pid'] and
            owner['process']['process_group']==owner['process']['session']==result['owned_qemu_pid'] and
            owner['process']['executable']==str(Path(protocol['runtime']['qemu']['path']).resolve()) and
            owner['process']['boot_id']==result['boot_id'], 'Direct QEMU owned-process receipt mismatch')
    authority=read(result['authority']['path'])
    require(result['wrapper_identity']['parent_pid']==authority['parent_pid'] and
            result['wrapper_identity']['boot_id']==result['boot_id'] and
            result['actual_qmp']['owned_qemu_pid']==result['owned_qemu_pid'] and
            result['actual_qmp']['all_vcpu_tids_owned'] is True, 'Owned wrapper/QMP PID joins differ')
    validate_qmp_journal(read(result['bindings']['qmp']['path']), result['actual_qmp'])
    require(result['qemu_argv'] == qemu_argv(protocol, job, result['qmp_socket']), 'Native launch differs')
    require(result['checks'] and all(result['checks'].values()), 'Native check failed')


def run(args):
    output = args.output.resolve(); output.mkdir(parents=True, exist_ok=False)
    result = {'kind': 'application_native_result', 'status': 'failed', 'started_unix_ns': time.time_ns(),
              'purpose': args.purpose, 'job_id': args.job_id, 'output': str(output), 'checks': {}}
    proc, master, slave, qmp_path, owner = None, None, None, None, None
    raw = bytearray(); journal = []
    try:
        from application_matrix import verify_protocol
        protocol = read(args.protocol); host = verify_protocol(protocol, full=False)
        require(protocol['kind'] == ('application_template' if args.purpose == 'functional' else 'application_protocol'), 'Wrong functional/evaluation protocol kind')
        definitions = protocol['gate_jobs'] if args.purpose == 'functional' else protocol['trials']
        matches = [row for row in definitions if row['id'] == args.job_id]; require(len(matches)==1, 'Unknown/nonunique job')
        job = matches[0]; protocol_bound = item(args.protocol)
        authority = item(args.authority); authority_review(authority, protocol_bound, job, args.purpose, output, live=True)
        selected = selected_bindings(protocol, job, protocol_bound)
        for bound in selected.values(): check(bound)
        result['execution_context']={'before':capture_context(protocol)}
        nonce = uuid.uuid4().hex
        qmp_path = Path('/tmp')/('pcmp-'+nonce+'.qmp'); require(not qmp_path.exists(), 'QMP socket already exists')
        argv = qemu_argv(protocol, job, qmp_path)
        result.update(protocol=protocol_bound, job=job, authority=authority, selected_before=selected, nonce=nonce,
                      source_build=protocol['builds'][job['system']]['receipt'], boot_id=host['boot_id'],
                      clock_code_bytes=protocol['clock_code_bytes'], qemu_argv=argv, qmp_socket=str(qmp_path),
                      wrapper_identity=owned_process.identity(os.getpid()))
        save(output/'result.json', result)
        master, slave = pty.openpty()
        with (output/'serial.log').open('xb') as serial, (output/'qemu.stderr').open('xb') as stderr, selectors.DefaultSelector() as selector:
            subprocess.run(['python3','-B','/operations/lease_guard.py'],check=True)
            proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=stderr, start_new_session=True,
                                    preexec_fn=owned_process.parent_death_guard(os.getpid()))
            result['owned_qemu_pid'] = proc.pid
            owner=owned_process.owned(proc,protocol['runtime']['qemu']['path'],result['wrapper_identity'])
            save(output/'owned-qemu.json',owner)
            os.close(slave); slave = None
            result['actual_qmp'] = qmp_setup(qmp_path, proc, job, host, output, owner)
            save(output/'result.json', result)
            selector.register(master, selectors.EVENT_READ)
            phase = 'boot'; deadline = time.monotonic()+protocol['timeouts']['boot']
            prompt = re.compile(rb'(?:^|[\r\n])[^\r\n]*[~/#] # ?$')
            while True:
                require(time.monotonic() < deadline, phase+' timed out')
                ready = selector.select(timeout=min(.25, max(0, deadline-time.monotonic())))
                if ready:
                    try: chunk = os.read(master, 65536)
                    except OSError as error:
                        if error.errno != errno.EIO: raise
                        chunk = b''
                    if chunk:
                        journal.append({'offset': len(raw), 'bytes': len(chunk), 'monotonic_ns': time.monotonic_ns()})
                        raw.extend(chunk); serial.write(chunk); serial.flush()
                        data = bytes(raw)
                        require(not rules.FAILURE.search(data.decode(errors='replace')), 'Native failure marker')
                        if phase == 'boot' and prompt.search(data[-65536:]):
                            os.write(master,clock_command(protocol,job,nonce,'pre').encode());phase='clock-pre';deadline=time.monotonic()+protocol['timeouts']['clock']
                        elif phase in ('clock-pre','clock-post') and arm_clock(master,data,journal,result,nonce,phase.split('-')[1]):
                            # Observe START promptly after GO. Serializing the
                            # full multi-vCPU configuration here would delay
                            # the receive timestamp. Persist at normal finalization.
                            pass
                        elif phase=='clock-pre' and re.search(rb'(?m)^APP_CLOCK_RC_'+nonce.encode()+rb'_pre:\d+\r*\n',data):
                            result['clock_exit_codes']={'pre':rc_marker(data,'APP_CLOCK_RC_'+nonce+'_pre')}
                            require(result['clock_exit_codes']['pre']==0,'Preclock failed')
                            result['clock']={'pre':rules.clock_review(data,journal,nonce,'pre',protocol,job['actual_workers'])}
                            result['workload_start']=re.search(rb'(?m)^APP_CLOCK_RC_'+nonce.encode()+rb'_pre:0\r*\n',data).end()
                            command=job['guest_command']+"; printf '\\nAPP_NATIVE_RC_"+nonce+":%s\\n' \"$?\"\n"
                            os.write(master,command.encode());phase='workload';deadline=time.monotonic()+protocol['timeouts']['workload']
                        elif phase=='workload' and re.search(rb'(?m)^APP_NATIVE_RC_'+nonce.encode()+rb':\d+\r*\n',data):
                            result['guest_exit_code']=rc_marker(data,'APP_NATIVE_RC_'+nonce)
                            require(result['guest_exit_code']==0,'Original application command failed')
                            result['workload_end']=re.search(rb'(?m)^APP_NATIVE_RC_'+nonce.encode()+rb':0\r*\n',data).end()
                            result['native_metric']=rules.native_metrics(data[result['workload_start']:result['workload_end']].decode(errors='replace'),job)
                            os.write(master,clock_command(protocol,job,nonce,'post').encode());phase='clock-post';deadline=time.monotonic()+protocol['timeouts']['clock']
                        elif phase=='clock-post' and re.search(rb'(?m)^APP_CLOCK_RC_'+nonce.encode()+rb'_post:\d+\r*\n',data):
                            result['clock_exit_codes']['post']=rc_marker(data,'APP_CLOCK_RC_'+nonce+'_post')
                            require(result['clock_exit_codes']['post']==0,'Postclock failed')
                            result['clock']['post']=rules.clock_review(data,journal,nonce,'post',protocol,job['actual_workers'])
                            os.write(master,b'poweroff -f\n');phase='shutdown';deadline=time.monotonic()+protocol['timeouts']['shutdown']
                    elif proc.poll() is None:
                        handle_serial_eof(selector, master, phase)
                if proc.poll() is not None:
                    # Drain buffered serial through EOF, preserving every byte.
                    if ready and chunk: continue
                    require(phase == 'shutdown' and proc.returncode in (0,33), 'VM exited before successful shutdown')
                    result.update(vm_exit_code=proc.returncode, clean_guest_shutdown=True); break
            result['workload_byte_range'] = [result['workload_start'],result['workload_end']]
        result['execution_context']['after']=capture_context(protocol)
        save(output/'receive-journal.json', journal)
        result['selected_after'] = selected_bindings(protocol, job, protocol_bound)
        for bound in result['selected_after'].values(): check(bound)
        result['bindings'] = {key:item(output/name) for key,name in {'serial':'serial.log','journal':'receive-journal.json','qmp':'qmp.json',
                                                                   'stderr':'qemu.stderr','owner':'owned-qemu.json'}.items()}
        result.update(status='passed', checks={'realized_clock_memory_cpus_affinity': True, 'raw_clock_host_probe': True,
                                              'original_native_launches_counts_and_metrics': True, 'unchanged_selected_inputs': True, 'clean_shutdown': True})
        validate_result(result, protocol, job, args.purpose, protocol_bound)
    except BaseException as error:
        result.update(status='failed', error=repr(error))
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.signal(signal.SIGINT, signal.SIG_IGN)
        if proc is not None and proc.poll() is None:
            result['forced_owned_qemu_cleanup'] = True
            try:
                if owner is None:
                    # Even an ownership-capture failure leaves a direct Popen
                    # handle; kill that still-live child, never a looked-up PID.
                    proc.kill();proc.wait(timeout=10)
                else:
                    result['owned_qemu_cleanup']=owned_process.terminate(owner,grace=5);proc.wait(timeout=5)
            except BaseException as cleanup_error:
                result['cleanup_error']=repr(cleanup_error)
                if proc.poll() is None: proc.kill();proc.wait(timeout=5)
            result['status'] = 'failed'
        for descriptor in (master,slave):
            if descriptor is not None:
                try: os.close(descriptor)
                except OSError: pass
        if qmp_path is not None:
            try: qmp_path.unlink()
            except FileNotFoundError: pass
        # Keep raw partial journals and failed receipts even on preflight/boot errors.
        save(output/'receive-journal.json', journal)
        result['ended_unix_ns'] = time.time_ns(); save(output/'result.json', result)
    print(json.dumps({'status':result['status'], 'job_id':args.job_id, 'error':result.get('error')}))
    return int(result['status'] != 'passed')


def interrupted(signum, frame):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise KeyboardInterrupt('terminated by signal '+str(signum))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--protocol', type=Path, required=True); parser.add_argument('--authority', type=Path, required=True)
    parser.add_argument('--purpose', choices=('functional','evaluation'), required=True)
    parser.add_argument('--job-id', required=True); parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try: return run(args)
    except (Exception, KeyboardInterrupt) as error:
        print('run_application: '+str(error), file=sys.stderr); return 2


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupted); signal.signal(signal.SIGINT, interrupted)
    raise SystemExit(main())
