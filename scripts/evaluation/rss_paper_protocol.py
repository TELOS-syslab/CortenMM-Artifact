#!/usr/bin/env python3
"""Prospective Linux full-descendant allocator RSS protocol and byte bindings."""
import math
import os
from pathlib import Path
import rss_owned_process as owned

EVIDENCE_TYPE='linux_full_descendant_rss_matrix'
APPS=('dedup','psearchy')
ALLOCATORS=('pt','tc')
MODES=('none','status')
LINUX_CMDLINE='console=ttyS0 rdinit=/usr/bin/busybox quiet mitigations=off hugepages=0 transparent_hugepage=never SHELL=/bin/sh LOGNAME=root HOME=/ USER=root PATH=/bin:/benchmark -- sh -l'


def qemu_argv(p,output):
    return [p['qemu']['path'],'-L',p['firmware']['data_dir'],'-bios',p['firmware']['bios']['path'],
        '--no-reboot','-smp','64','-m','128G',
        '-machine','q35,kernel-irqchip=split','-cpu','host,migratable=off,-pcid,+x2apic',
        '--enable-kvm','-kernel',p['inputs']['kernel']['path'],'-initrd',p['inputs']['archive']['path'],
        '-drive','if=none,format=raw,id=x0,file='+p['inputs']['benchmark_disk']['path']+',snapshot=on',
        '-device','virtio-blk-pci,bus=pcie.0,addr=0x6,drive=x0,serial=vbench_data,disable-legacy=on,disable-modern=off,queue-size=64,num-queues=1,config-wce=off,request-merging=off,write-cache=off,backend_defaults=off,discard=off,event_idx=off,indirect_desc=off,ioeventfd=off,queue_reset=off',
        '-drive','if=none,format=raw,id=results,file='+str(Path(output)/'guest/results.img'),
        '-device','virtio-blk-pci,bus=pcie.0,addr=0x7,drive=results,serial=vbench_results,num-queues=1',
        '-append',LINUX_CMDLINE,'-qmp',f"tcp:127.0.0.1:{p['qmp_port']},server,nowait",'-nic','none','-nographic']


def trials(purpose='evaluation'):
    repeats=range(1,6)if purpose=='evaluation'else[1]
    return [dict(id=f'{purpose}-{repeat:02d}-{app}-n064',purpose=purpose,repeat=repeat,
                 workload=app,guest_cpus=64,memory_gib=128,requested_workers=64,
                 process_runs=4,order_offset=repeat-1)
            for repeat in repeats for app in (APPS if repeat%2 else tuple(reversed(APPS)))]


def design():
    return dict(schema_version=3,evidence_type=EVIDENCE_TYPE,trials=trials(),
                functional_gates=trials('functional'),fresh_guests=10,fresh_process_runs=40,
                independent_guests_per_cell=5,interval_ms=20,minimum_nonempty_samples=10,
                results_gib=16,process_timeout_seconds=1800,vm_timeout_seconds=10800,
                boot_timeout_seconds=1800,qmp_port=15379,
                scope='Linux root and all owned descendants until ECHILD; summed process status RSS',
                primary_metric='sampled_peak_sum_rss_bytes',overhead_minimum_ratio=.95,
                confidence=.95,bootstrap_resamples=5000,
                statistics='Median sampled peaks and deterministic two-sided95% independent-boot bootstrap; paired within-boot status/none native throughput ratios',
                exclusions=['No failed or slow run is filtered. Functional guests are excluded from the ten evaluation boots.',
                            'RSS can double-count shared pages and is not unique physical memory or allocator heap charge.',
                            'Periodic sequential proc scans miss short-lived processes/peaks; missing counters remain null.',
                            'No time-axis stretching, smoothing, synthetic tails or trace selection.',
                            'Unsampled controls only wait/reap: periodic RSS and ownership scans are off.',
                            'Every observed/reaped native exit must be0. Statuses consumed by an intermediate parent are unavailable; Psearchy itself ignores its worker wait statuses.',
                            'Actual read-only Podman inspect joins /run/.containerenv id/imageid; explicit SeaBIOS and complete QEMU datadir bytes are bound.',
                            'New64-worker/64-vCPU/128GiB/20ms protocol; historical RSS worker count/period/units are unproven.'])


def validate_plan(p):
    for key,value in design().items():
        if p.get(key)!=value:raise ValueError('RSS frozen policy differs: '+key)


def helpers():
    root=Path(__file__).resolve().parents[2]
    names=['prepare_rss_paper.py','rss_paper_protocol.py','rss_paper_matrix.py',
           'summarize_rss_paper.py','run_memory_rss.py','run_memory_rss_guest.py',
           'collect_rss.py','collect_rss_tree.py','collect_memory.py','rss_owned_process.py','rss_execution_context.py',
           'run_rss_vm.py','results_disk.py','summarize.py']
    result={name:owned.item(root/'scripts/evaluation'/name)for name in names}
    for name in ['scripts/breakdown/run_guest.py','scripts/step_by_step_scripts/start_linux.sh']:
        result[name]=owned.item(root/name)
    return result


def validate_host(host,live=False):
    if (host.get('kind')!='rss_paper_host_preflight'or host.get('status')!='passed'or
        host.get('required_cpus')!=64 or host.get('required_memory_bytes')!=128*1024**3 or
        len(set(host['allowed_cpus']))<64 or host['meminfo']['MemAvailable']<128*1024**3 or
        host['kvm_api_version']!=12 or host.get('checks')!={
            'enough_cpus':True,'enough_available_memory':True,'kvm_api12':True}):
        raise ValueError('RSS requires passing64-CPU/128GiB physical-host preflight')
    if live:
        boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        if boot!=host['kernel_boot_id']:raise ValueError('RSS host boot changed')
        memory={k:int(v.split()[0])*1024 for k,v in
            (line.split(':',1)for line in Path('/proc/meminfo').read_text().splitlines())}
        if sorted(os.sched_getaffinity(0))!=host['allowed_cpus']or memory['MemAvailable']<128*1024**3:
            raise ValueError('RSS current allowed CPUs or available memory changed')


def verify_bindings(p,live=False,verified=None):
    validate_plan(p)
    checked=set()if verified is None else verified
    bindings=[*p['helpers'].values(),*p['inputs'].values(),p['qemu'],p['python'],p['host_receipt'],p['source_plan'],p['context']]
    for bound in bindings:
        key=(bound['path'],bound['sha256'])
        if key not in checked:owned.check_item(bound);checked.add(key)
    if p['helpers']!=helpers():raise ValueError('RSS runtime/transport/analysis helper bytes or staged paths differ')
    if p['python_executable']!=p['python']['path']:raise ValueError('RSS Python interpreter differs')
    host=owned.read(p['host_receipt']['path']);validate_host(host,live)
    plan=owned.read(p['source_plan']['path']);validate_plan(plan)
    if plan['kind']!='rss_paper_source_plan':raise ValueError('Need prospective RSS source plan')
    if plan['helpers']!=p['helpers']:raise ValueError('Source plan helper bindings differ')
    context=owned.read(p['context']['path'])
    if (context.get('kind')!='rss_paper_input_context'or context.get('status')!='passed'or
        context.get('inputs')!=p['inputs']or not context.get('physical_host')or
        not context.get('container_image')or not context.get('source_build_provenance')or
        not context.get('exclusive_resource_and_lease_context')):
        raise ValueError('Bind original input/build/container/host/lease context explicitly')
    from rss_execution_context import validate_context
    if validate_context(context)['firmware']!=p['firmware']:
        raise ValueError('RSS explicit BIOS/datadir identity differs')
    owned.check_item(context['physical_host'])
    physical=owned.read(context['physical_host']['path']);validate_host(physical)
    if physical['kernel_boot_id']!=host['kernel_boot_id']:
        raise ValueError('Physical-host and container preflight boot identities differ')
    if not isinstance(context['source_build_provenance'],list):
        raise ValueError('Source/build provenance must contain original bound receipt files')
    for receipt in context['source_build_provenance']:owned.check_item(receipt)
    if host['prepared_unix']>p['prepared_unix']:
        raise ValueError('Host receipt postdates prospective template')
    return host


def argv(p,trial,output):
    return [p['python_executable'],p['helpers']['run_memory_rss.py']['path'],
            '--system','linux','--workload',trial['workload'],'--output',str(output),
            '--threads','64','--cpus','64','--repeats','1','--order-offset',str(trial['order_offset']),
            '--memory-gib','128','--interval-ms','20','--full-descendants',
            '--runtime-context',p['context']['path'],
            '--results-gib',str(p['results_gib']),'--timeout',str(p['process_timeout_seconds']),
            '--vm-timeout',str(p['vm_timeout_seconds']),'--qmp-port',str(p['qmp_port']),
            '--kernel',p['inputs']['kernel']['path'],'--archive',p['inputs']['archive']['path'],
            '--benchmark-disk',p['inputs']['benchmark_disk']['path']]


def guest_script():
    return '#!/bin/sh\nset -eu\nmkdir -p /benchmark/bin/vm_scale_bench_data\nmountpoint -q /benchmark/bin/vm_scale_bench_data || mount -t ext2 /dev/vda /benchmark/bin/vm_scale_bench_data\npython3 /results/run_memory_rss_guest.py\n'


def transport_argv(p,output):
    output=Path(output)
    command=[p['python_executable'],p['helpers']['scripts/breakdown/run_guest.py']['path'],
        '--system','linux','--output',str(output/'guest'),'--script',str(output/'guest.sh'),'--skip-summary',
        '--cpus','64','--memory-gib','128','--qmp-port',str(p['qmp_port']),
        '--timeout',str(p['vm_timeout_seconds']),'--results-gib','16',
        '--owned-linux-rss','--root-owner-receipt',str(output/'root-runtime.json')]
    command+=['--runtime-context',p['context']['path']]
    for path in [output/'config.json',*[Path(p['helpers'][name]['path'])for name in [
        'collect_memory.py','collect_rss.py','collect_rss_tree.py','run_memory_rss_guest.py']]]:
        command+=['--payload-file',str(path)]
    for name in ['archive','kernel','benchmark_disk']:
        command+=['--'+name.replace('_','-'),p['inputs'][name]['path']]
    return command


def vm_command():
    return 'mkdir -p /results && mount -t ext2 /dev/vdb /results && PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin sh /results/run.sh; rc=$?; sync; umount /results; test "$rc" = 0'


def vm_argv(p,output):
    output=Path(output);root=Path(p['helpers']['run_rss_vm.py']['path']).parents[2]
    command=[p['python_executable'],p['helpers']['run_rss_vm.py']['path'],'--output',str(output/'guest/vm'),
        '--cwd',str(root),'--command',vm_command(),'--qmp-port',str(p['qmp_port']),'--cpus','64',
        '--timeout',str(p['vm_timeout_seconds']),'--shutdown','poweroff -f','--quiet',
        '--expected-qemu',p['qemu']['path'],'--expected-memory-gib','128',
        '--root-owner-receipt',str(output/'root-runtime.json'),'--runtime-context',p['context']['path']]
    for name in ['kernel','archive']:command+=['--artifact',p['inputs'][name]['path']]
    return command+['--','bash',p['helpers']['scripts/step_by_step_scripts/start_linux.sh']['path'],'64','128']


def positive(value,label):
    if not isinstance(value,(int,float))or isinstance(value,bool)or not math.isfinite(value)or value<=0:
        raise ValueError('Invalid positive native '+label)
    return value
