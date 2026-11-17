"""Fresh complete48/1440 native matrix using qualified retained canonical inputs."""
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
import urllib.request
import uuid
import application_protocol as rules
import application_cgroup as cgroup
import application_selection as selection
import owned_process
import rss_execution_context as context
from application_inputs import PATHS

item, check, read, require = rules.item, rules.check, rules.read, rules.require


def save(path, value, exclusive=False):
    path = Path(path)
    if exclusive:
        with path.open('x') as stream:
            json.dump(value, stream, indent=2)
            stream.write('\n')
    else:
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(json.dumps(value, indent=2) + '\n')
        temporary.replace(path)


def checkpoint():
    subprocess.run(['python3', '-B', '/operations/lease_guard.py'], check=True)
    config = read('/operations/runtime.json')
    with urllib.request.urlopen(config['lock_url'], timeout=20) as response:
        leases = json.load(response)['machines']['avalon']['leases']
    return any(x['state'] == 'waiting' and x['priority'] > 50 for x in leases) or Path('/operations/YIELD_AFTER_GUEST').exists()


def bindings(value):
    result = {}
    def walk(value):
        if isinstance(value, dict):
            if {'path', 'bytes'} <= value.keys():
                bound = dict(path=value['path'], bytes=value['bytes'])
                require(bound['path'] not in result or result[bound['path']] == bound, 'Conflicting retained input metadata')
                result[bound['path']] = bound
            else:
                for child in value.values():
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
    walk(value)
    return list(result.values())


def content_check(bound):
    check({key: bound[key] for key in ('path', 'bytes')})


def verify_protocol(protocol, full=True, current=True):
    require(protocol['kind'] in ('application_template', 'application_protocol'), 'Wrong application protocol')
    require(protocol['input_policy'] in ('retained-qualified-canonical-products-no-new-build',
            'fresh-qualified-fixed-source-products-no-build-during-guest'), 'Selected input scope differs')
    require(protocol['firmware_policy']==rules.FIRMWARE_POLICY,'Per-system native firmware policy differs')
    require(protocol['runtime']['bios_linux']['path']==str(Path(protocol['qemu_data_dir'])/'bios-256k.bin')and
            protocol['runtime']['bios_corten']['path']=='/root/ovmf/release/OVMF.fd','Require native Linux SeaBIOS and accepted Corten OVMF')
    require(protocol['trials'] == rules.jobs() and protocol['gate_jobs'] == rules.jobs(True), 'Complete original48/1440 design/order differs')
    require(protocol['qualifications'] == rules.QUALIFICATIONS and protocol['timeouts'] == rules.TIMEOUTS, 'Scientific scope/deadlines changed')
    require(protocol['helpers'] == rules.helpers(), 'Actual read-only helper set differs')
    require(protocol['clock_code'] == rules.CLOCK_CODE and protocol['clock_code_bytes'] == len(rules.CLOCK_CODE.encode()), 'Declared original clock code differs')
    for bound in [protocol['interpreter'], protocol['host_receipt'], protocol['execution_context'], protocol['guest_inputs_manifest']]:
        content_check(bound)
    host = read(protocol['host_receipt']['path'])
    require(host['kind'] == 'application_physical_host' and host['status'] == 'passed' and host['checks'] and
            all(value is True for value in host['checks'].values()), 'Actual host admission incomplete')
    require(len(set(host['allowed_cpus'])) >= 384 and host['allowed_cpus'] == sorted(set(host['allowed_cpus'])) and
            host['meminfo']['MemAvailable'] >= 800 * 2**30, 'Actual384CPU/800GiB host allocation incomplete')
    actual = context.validate_context(read(protocol['execution_context']['path']), verify_files=full)
    require(actual['image_id'] == rules.IMAGE, 'Actual immutable recovered image differs')
    cgroup.validate(protocol['runtime_cgroup_limits'], host)
    if current:
        subprocess.run(['python3', '-B', '/operations/lease_guard.py'], check=True)
        require(host['boot_id'] == Path('/host-boot-id').read_text().strip() and host['allowed_cpus'] == sorted(os.sched_getaffinity(0)), 'Current boot/affinity differs')
        context.capture(protocol['execution_context']['path'])
        require(int(Path('/proc/1/stat').read_text().rsplit(') ', 1)[1].split()[19]) == protocol['runtime_pid1_start_ticks'], 'Actual runtime PID1 session changed')
        require(cgroup.capture(host) == protocol['runtime_cgroup_limits'], 'Actual inherited limits changed')
    require(set(protocol['builds']) == set(rules.SYSTEMS), 'Missing native system input')
    configs = [selection.verify(protocol['builds'][system], system, full=full) for system in rules.SYSTEMS if system != 'linux']
    fresh = protocol['input_policy'] == 'fresh-qualified-fixed-source-products-no-build-during-guest'
    require(all((row['kind'] == 'application_fresh_fixed_build') == fresh for row in configs),
            'Actual native build kind differs from declared product policy')
    require(len({row['compiler_version'] for row in configs}) == 1, 'Actual original compilers differ')
    require(all(row['payload'] == protocol['runtime']['initramfs'] for row in configs), 'Retained common payload selection differs')
    linux = protocol['builds']['linux']
    content_check(linux['receipt'])
    actual_linux = read(linux['receipt']['path'])
    require(actual_linux['kind'] == 'retained_original_performance_linux' and actual_linux['kernel'] == linux['kernel'] and
            actual_linux['direct_cold_byte_comparison'] is True and actual_linux['memory_diagnostic_kernel'] is False and
            actual_linux['original_config'] is None and actual_linux['original_symbols'] is None, 'Original performance Linux qualification differs')
    require(protocol['guest_inputs'] == read(protocol['guest_inputs_manifest']['path']) and
            protocol['guest_inputs']['kind'] == 'application_original_payload_inputs' and
            protocol['guest_inputs']['payload'] == protocol['runtime']['initramfs'] and
            set(protocol['guest_inputs']['files']) == set(PATHS) and
            protocol['guest_inputs']['original_script_bytes_and_executable_modes_compared'] is True, 'Actual original guest input scope differs')
    if full:
        for bound in bindings({key: protocol[key] for key in ('builds', 'runtime', 'guest_inputs', 'helpers')}):
            content_check(bound)
            require(os.statvfs(bound['path']).f_flag & os.ST_RDONLY, 'Selected native input/helper is writable')
    if protocol['kind'] == 'application_protocol':
        content_check(protocol['template'])
        content_check(protocol['gates'])
        template = read(protocol['template']['path'])
        require(template['kind'] == 'application_template' and all(protocol[k] == v for k, v in template.items() if k != 'kind'), 'Frozen protocol differs from prospective template')
    return host


def freeze(args):
    protocol=read(args.template);verify_protocol(protocol)
    require(protocol['kind']=='application_template','Require fresh template')
    gates=read(args.gates/'ledger.json')
    require(gates['protocol']==item(args.template) and gates['purpose']=='functional' and gates['status']=='complete','Require complete48new canonical-product gates')
    verify_ledger(gates,protocol,args.gates,require_complete=True)
    require(gates['started_unix_ns']>protocol['prepared_unix_ns'],'Gates predate template')
    result=dict(protocol,kind='application_protocol',template=item(args.template),gates=item(args.gates/'ledger.json'),frozen_unix_ns=time.time_ns())
    save(args.output,result,exclusive=True)

def verify_trial(path, protocol, job, purpose, protocol_bound):
    from application_runtime import validate_result
    result = read(path)
    validate_result(result, protocol, job, purpose, protocol_bound)
    for bound in result['bindings'].values():
        content_check(bound)
    return result

def validate_ledger_shape(record, protocol, output):
    expected = protocol['gate_jobs'] if record['purpose'] == 'functional' else protocol['trials']
    require(len(record['jobs']) == len(expected), 'Incomplete ledger scope')
    for row, definition in zip(record['jobs'], expected):
        require({key: row[key] for key in definition if key != 'status'} == {key: value for key, value in definition.items() if key != 'status'}, 'Ledger job changed')
        require(row['status'] in ('planned','running','passed','failed','interrupted','invalidated'), 'Unknown job status')
        attempts = row['attempts']
        require(len(attempts) <= 1 and (row['status'] != 'planned' or not attempts), 'Retries or planned attempt')
        if attempts:
            require(attempts[0]['output'] == str((Path(output)/'jobs'/row['id']/'attempt-0001').resolve()), 'Attempt path differs')
        if row['status'] == 'passed':
            require(len(attempts) == 1 and attempts[0]['status'] == 'passed' and attempts[0]['exit_code'] == 0 and attempts[0]['result'] and
                    attempts[0]['owned_qemu_fallback']['status']=='already_gone', 'No unique successful native attempt/clean ownership release')

def verify_ledger(record, protocol, output, require_complete=False):
    validate_ledger_shape(record, protocol, output)
    for row in record['jobs']:
        if row['status'] == 'passed':
            attempt = row['attempts'][0]; check(attempt['result']); check(attempt['driver'])
            result=verify_trial(attempt['result']['path'], protocol, row, record['purpose'], record['protocol'])
            require(result['wrapper_identity']==attempt['wrapper_identity'], 'Native wrapper PID/start identity differs')
            check(attempt['closed_invocation'])
            require(attempt['closed_invocation']['path'] == attempt['invocation'], 'Wrong closed cohort receipt')
            invocation = read(attempt['invocation'])
            require(invocation['status'] == 'passed' and invocation['after_inputs_verified'] is True, 'Attempt cohort lost immutable input validation')
            authority=read(attempt['result']['path'])['authority']
            require(authority==attempt['authority'] and authority in invocation['authorities'] and
                    read(authority['path'])['job_ids']==[row['id']] and invocation['protocol']==record['protocol'] and
                    invocation['purpose']==record['purpose'], 'Native unique-job authority/invocation binding mismatch')
    if require_complete:
        require(all(row['status'] == 'passed' for row in record['jobs']), 'Missing/failed guest; do not summarize partial numbers')

def run_jobs(args, purpose):
    output = args.output.resolve(); output.mkdir(parents=True, exist_ok=True)
    calls = output/'invocations'; calls.mkdir(exist_ok=True)
    invocation_dir = calls/(str(time.time_ns())+'-'+uuid.uuid4().hex[:8]); invocation_dir.mkdir()
    invocation_file = invocation_dir/'invocation.json'
    invocation = {'kind': 'application_invocation', 'status': 'starting', 'started_unix_ns': time.time_ns(), 'argv': sys.argv,
                  'protocol': {'path': str(args.protocol.resolve())}, 'purpose': purpose, 'after_inputs_verified': False}
    save(invocation_file, invocation, exclusive=True)
    record, proc = None, None
    try:
        with (output/'.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
            protocol = read(args.protocol); host = verify_protocol(protocol)
            require(protocol['kind'] == ('application_template' if purpose == 'functional' else 'application_protocol'), 'Wrong gate/evaluation protocol')
            protocol_bound = item(args.protocol); invocation['protocol'] = protocol_bound
            if purpose == 'evaluation':
                check(protocol['gates']); check(protocol['template'])
            ledger = output/'ledger.json'
            if args.resume:
                record = read(ledger)
                require(record['protocol'] == protocol_bound and record['purpose'] == purpose, 'Resume protocol/purpose changed')
                validate_ledger_shape(record, protocol, output)
                for row in record['jobs']:
                    if row['status'] == 'running':
                        row['status'] = 'interrupted'; row['attempts'][0]['status'] = 'interrupted'
                require(not any(row['status'] in ('failed','interrupted','invalidated') for row in record['jobs']),'Failed/interrupted guest cannot be retried or salvaged')
                verify_ledger(record, protocol, output)
            else:
                require(not ledger.exists() and not (output/'jobs').exists(), 'Existing ledger; resume explicitly')
                definitions = protocol['gate_jobs'] if purpose == 'functional' else protocol['trials']
                record = {'kind': 'application_ledger', 'schema_version': 1, 'protocol': protocol_bound, 'purpose': purpose,
                          'started_unix_ns': time.time_ns(), 'status': 'running', 'invocations': [],
                          'jobs': [dict(copy.deepcopy(job), attempts=[]) for job in definitions]}
            record['invocations'].append(str(invocation_file)); save(ledger, record)
            planned = [row for row in record['jobs'] if row['status'] == 'planned']
            if args.max_trials is not None:
                require(args.max_trials > 0, 'Positive max-trials required'); planned = planned[:args.max_trials]
            invocation['authorities']=[];invocation['status']='running';save(invocation_file,invocation)
            for row in planned:
                if checkpoint():break
                authority = {'kind': 'application_invocation_authority', 'protocol': protocol_bound, 'purpose': purpose,
                             'output_root': str(output), 'parent_pid': os.getpid(), 'parent_start_ticks': Path('/proc/self/stat').read_text().rsplit(') ',1)[1].split()[19],
                             'job_ids': [row['id']], 'selected_inputs_verified_at_start': True,
                             'created_unix_ns': time.time_ns(), 'invocation': str(invocation_file)}
                authority_path = invocation_dir/(row['id']+'-authority.json'); save(authority_path, authority, exclusive=True)
                invocation['authorities'].append(item(authority_path)); invocation['status'] = 'running'; save(invocation_file, invocation)
                destination = output/'jobs'/row['id']/'attempt-0001'; destination.parent.mkdir(parents=True)
                argv = [protocol['interpreter']['path'], protocol['helpers']['application_runtime.py']['path'], '--protocol', str(args.protocol.resolve()),
                        '--purpose', purpose, '--job-id', row['id'], '--output', str(destination), '--authority', str(authority_path)]
                attempt = {'number': 1, 'status': 'running', 'started_unix_ns': time.time_ns(), 'argv': argv,
                           'output': str(destination), 'invocation': str(invocation_file), 'authority': item(authority_path)}
                row.update(status='running', attempts=[attempt]); save(ledger, record)
                try:
                    driver = destination.parent/'driver.log'
                    with driver.open('xb') as stream:
                        proc = subprocess.Popen(argv, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True,
                                                preexec_fn=owned_process.parent_death_guard(os.getpid()))
                        attempt['wrapper_identity']=owned_process.identity(proc.pid);save(ledger,record)
                        exit_code = proc.wait()
                    attempt['owned_qemu_fallback']=owned_process.cleanup_file(destination/'owned-qemu.json',attempt['wrapper_identity'],grace=5)
                    result_path = destination/'result.json'
                    passed = False
                    if exit_code == 0 and result_path.exists() and attempt['owned_qemu_fallback']['status']=='already_gone':
                        verify_trial(result_path, protocol, row, purpose, protocol_bound); passed = True
                    attempt.update(status='passed' if passed else 'failed', exit_code=exit_code, ended_unix_ns=time.time_ns(),
                                   result=item(result_path) if result_path.exists() else None, driver=item(driver))
                    row['status'] = attempt['status']; save(ledger, record)
                    proc = None
                    if not passed and not args.keep_going:
                        break
                except BaseException as error:
                    signal.signal(signal.SIGTERM,signal.SIG_IGN);signal.signal(signal.SIGINT,signal.SIG_IGN)
                    if proc and proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGTERM)
                        try: proc.wait(timeout=20)
                        except subprocess.TimeoutExpired: os.killpg(proc.pid, signal.SIGKILL); proc.wait()
                    if proc and attempt.get('wrapper_identity'):
                        attempt['owned_qemu_fallback']=owned_process.cleanup_file(destination/'owned-qemu.json',attempt['wrapper_identity'],grace=5)
                    row['status'] = 'interrupted'; attempt.update(status='interrupted', error=repr(error), ended_unix_ns=time.time_ns())
                    save(ledger, record); raise
            verify_protocol(protocol)
            invocation.update(status='passed', after_inputs_verified=True, ended_unix_ns=time.time_ns()); save(invocation_file, invocation)
            for row in record['jobs']:
                if row['attempts'] and row['attempts'][0].get('invocation') == str(invocation_file):
                    row['attempts'][0]['closed_invocation'] = item(invocation_file)
            record['status'] = 'complete' if all(row['status'] == 'passed' for row in record['jobs']) else 'failed' if any(row['status'] in ('failed','interrupted','invalidated') for row in record['jobs']) else 'checkpoint'
            save(ledger, record)
    except BaseException as error:
        invocation.update(status='failed', error=repr(error), ended_unix_ns=time.time_ns()); save(invocation_file, invocation)
        if record:
            for row in record['jobs']:
                if row['attempts'] and row['attempts'][0].get('invocation') == str(invocation_file) and row['status'] == 'passed':
                    row['status'] = 'invalidated'; row['attempts'][0]['status'] = 'invalidated'
            record['status'] = 'failed'; save(output/'ledger.json', record)
        print('Invocation failed: '+str(error), file=sys.stderr); return 2
    print(json.dumps({'status': record['status'], 'completed': sum(row['status']=='passed' for row in record['jobs']), 'total': len(record['jobs'])}))
    return 3 if record['status']=='checkpoint' else int(record['status']=='failed')


def template(args):
    selected=read(args.selections)
    require(set(selected)==set(rules.SYSTEMS)-{'linux'},'All4qualifiedCorten input selections required')
    linux=read(args.linux_selection)
    selected['linux']=dict(kernel=linux['kernel'],receipt=item(args.linux_selection))
    runtime=read(args.runtime_inputs)['runtime_inputs']
    proof=context.validate_context(read(args.execution_context))
    context.capture(args.execution_context)
    require(runtime['bios_linux']==proof['firmware']['bios'],'Actual context must join Linux default firmware')
    runtime=dict(runtime,firmware_inventory=proof['firmware']['data_inventory'])
    host=read(args.host_receipt)
    result=dict(kind='application_template',prepared_unix_ns=time.time_ns(),
                input_policy=('fresh-qualified-fixed-source-products-no-build-during-guest'
                    if all(read(row['receipt']['path'])['kind']=='application_fresh_fixed_build'
                           for system,row in selected.items() if system!='linux')
                    else 'retained-qualified-canonical-products-no-new-build'),
                firmware_policy=dict(rules.FIRMWARE_POLICY),
                trials=rules.jobs(),gate_jobs=rules.jobs(True),qualifications=rules.QUALIFICATIONS,
                interpreter=item(sys.executable),builds=selected,runtime=runtime,qemu_data_dir=proof['firmware']['data_dir'],
                host_receipt=item(args.host_receipt),execution_context=item(args.execution_context),
                runtime_pid1_start_ticks=int(Path('/proc/1/stat').read_text().rsplit(') ',1)[1].split()[19]),
                runtime_cgroup_limits=cgroup.capture(host),guest_inputs_manifest=item(args.guest_inputs),
                guest_inputs=read(args.guest_inputs),helpers=rules.helpers(),timeouts=rules.TIMEOUTS,
                clock_code=rules.CLOCK_CODE,clock_code_bytes=len(rules.CLOCK_CODE.encode()),
                resource_authority=read('/operations/runtime.json')['lease'],
                bulk_content_policy='Direct source/SDK/ELF/ISO/payload comparisons before admission; actual read-only inputs; native context and input metadata checked before/after each guest')
    verify_protocol(result)
    save(args.output,result,exclusive=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    p=commands.add_parser('template')
    for name in ('selections','linux-selection','runtime-inputs','execution-context','host-receipt','guest-inputs','output'):
        p.add_argument('--'+name,type=Path,required=True)
    p=commands.add_parser('freeze')
    for name in ('template','gates','output'):p.add_argument('--'+name,type=Path,required=True)
    for name in ('gates','run'):
        p=commands.add_parser(name)
        for field in ('protocol','output'):p.add_argument('--'+field,type=Path,required=True)
        p.add_argument('--resume',action='store_true');p.add_argument('--max-trials',type=int,required=True)
    args=parser.parse_args();args.keep_going=False
    if args.command=='template':template(args);return 0
    if args.command=='freeze':freeze(args);return 0
    require(args.max_trials>0,'Positive checkpoint size required')
    return run_jobs(args,'functional' if args.command=='gates' else 'evaluation')


if __name__=='__main__':
    def interrupted(signum,frame):
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        raise KeyboardInterrupt('Owned application matrix interrupted')
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGINT,interrupted)
    raise SystemExit(main())
