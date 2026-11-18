#!/usr/bin/env python3
"""Strict raw adapter for the complete prospective Linux descendant RSS matrix."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import statistics
import rss_owned_process as owned
import rss_paper_protocol as rules
from run_memory_rss_guest import execution_order
from summarize import interval

EVIDENCE_TYPE=rules.EVIDENCE_TYPE
read=owned.read
item=owned.item


def require(condition,message):
    if not condition:raise ValueError(message)


def local_item(bound,path):
    require(Path(bound['path']).resolve()==Path(path).resolve(),'Raw artifact outside its original local directory')
    owned.check_item(bound)


def jsonlines(path):return [json.loads(line)for line in Path(path).read_text().splitlines()]


def stat_identity(raw):
    pid=int(raw.split(' ',1)[0]);fields=raw.rsplit(') ',1)[1].split()
    return dict(pid=pid,start_ticks=int(fields[19]),ppid=int(fields[1]),state=fields[0],
                process_group=int(fields[2]),session=int(fields[3]))


def process_key(row):return row['pid'],row['start_ticks']


def verify_row(row):
    actual=stat_identity(row['raw_stat'])
    require(all(row[key]==value for key,value in actual.items()),'Proc stat identity differs')
    return process_key(row)


def native_rate(text,app):
    if app=='dedup':
        values=re.findall(r'^\s*\[Result Summary\]\s*64\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*$',text,re.M)
    else:
        headers=re.findall(r'^\s*(\d+):\s*[0-9.]+u\s+[0-9.]+s\s+[0-9.]+r.*?throughput:',text,re.M)
        require(headers==['64'],'Psearchy native result must report exactly64 workers')
        values=re.findall(r'^total throughput:\s*([0-9]+(?:\.[0-9]+)?)\s+jobs/hour\s*$',text,re.M)
    require(len(values)==1,'Require exactly one native64-worker throughput result')
    return rules.positive(float(values[0]),'jobs/hour')


def verify_process(directory,p,trial,allocator,mode,guest_boot_id):
    directory=Path(directory);r=read(directory/'summary.json');w=read(directory/'workload.json')
    app=trial['workload'];binary='/benchmark/bin/'+app+'/'+('dedup'if app=='dedup'else'pedsort')+('-tc'if allocator=='tc'else'')
    allocators,modes=execution_order(0,trial['order_offset'],False)
    require(w['allocator']==allocator and w['sampling']==mode and w['threads']==64 and
        w['repeat']==1 and w['order_iteration']==trial['order_offset']and w['guest_cpus']==64 and
        w['order']==allocators and w['modes']==modes,'Guest allocator/order/worker identity differs')
    require(r['kind']=='linux_full_descendant_rss'and r['schema_version']==3 and r['status']=='passed'and
        r['full_descendants']is True and r['all_descendants_reaped']is True and r['exit_status']==0 and
        not r['timed_out']and r['interrupted_signal']is None and 'error'not in r and 'cleanup_error'not in r and
        r['system_label']=='linux'and r['proc_profile']=='linux'and r['workload_threads']==64 and
        r['guest_boot_id']==guest_boot_id and r['requested_interval_ms']==20 and
        r['timeout_seconds']==p['process_timeout_seconds']and r['smaps_rollup_enabled']is False and
        r['sampling_enabled']==(mode=='status')and r['workload_id']==app+'-'+allocator,
        'Require successful complete Linux descendant lifetime with exact protocol')
    require(r['program']['path']==binary and r['program']['sha256']==w['binary']['sha256']and
        w['binary']['path']==binary and r['command'][0]==binary,'Actual allocator binary differs')
    expected_command=[binary,'-c','-p','-v','-t','64','-i','/root/800MB.txt','-o','/test/output.dat.ddp']if app=='dedup'else[binary,'-t','/benchmark/test_db/db','-c','64','-m','512']
    require(r['command']==expected_command,'Native benchmark command differs')
    names=['stdout','stderr','samples.jsonl','process-events.jsonl']
    require([a['path']for a in r['artifacts']]==names,'Missing or extra collector artifacts')
    for bound in r['artifacts']:
        path=directory/bound['path']
        require(path.stat().st_size==bound['bytes']and item(path)['sha256']==bound['sha256'],'Collector raw bytes changed')
    rate=native_rate((directory/'stdout').read_text(),app)
    require((directory/'stderr').read_bytes()==b'','Native allocator workload emitted stderr; audit before acceptance')
    events=jsonlines(directory/'process-events.jsonl');known={};reaped={};root_starts=[];echild=[]
    require(events and events[0]['event']=='subreaper_enabled'and events[0]['collector']==r['collector_identity'],'Missing subreaper ownership proof')
    require(events[0]['original']==0,'Collector inherited another subreaper context')
    for event in events:
        require(r['begin_monotonic_ns']<=event['monotonic_ns']<=r['end_monotonic_ns'],'Event outside complete lifetime')
        kind=event['event']
        if kind=='owned_process_discovered':
            row=event['identity'];key=verify_row(row)
            require(key not in known,'Duplicate discovery identity')
            require(row['ppid']==r['collector_identity']['pid']or any(x['pid']==row['ppid']for x in known.values()),'Discovered process outside owned ancestry')
            known[key]=row
        elif kind=='root_started':root_starts.append(event)
        elif kind=='owned_process_reaped':
            row=event['identity'];key=verify_row(row)
            require(key in known and key not in reaped and row['ppid']==r['collector_identity']['pid'],'Reap identity outside owned children')
            require(os.waitstatus_to_exitcode(event['wait_status'])==event['exit_code'],'Native wait status differs')
            reaped[key]=event['exit_code']
            require(event['exit_code']==0,'Observed/reaped native descendant exited nonzero')
        elif kind=='owned_tree_echild':echild.append(event)
        elif kind not in ['subreaper_enabled']:raise ValueError('Successful run contains cleanup/signal/unknown ownership event')
    root=r['root_identity'];verify_row(root);verify_row(r['collector_identity'])
    require(len(root_starts)==1 and root_starts[0]['identity']==root and root_starts[0]['command']==r['command']and
        root['ppid']==r['collector_identity']['pid']and root['process_group']==root['pid']and root['session']==root['pid'],
        'Root launch ownership/session differs')
    require(reaped.get(process_key(root))==0 and len(echild)==1 and events[-1]==echild[0],
        'Native root exit and final ECHILD required')
    require(r['owned_processes']==[dict(pid=pid,start_ticks=ticks)for pid,ticks in sorted(known)]and
        r['reaped_processes']==[dict(pid=pid,start_ticks=ticks,exit_code=code)for(pid,ticks),code in sorted(reaped.items())],
        'Process ownership/reap summary differs from raw events')
    samples=jsonlines(directory/'samples.jsonl');values=[];pte_values=[];stamps=[];durations=[];trace=[]
    for sample in samples:
        stamp=sample['monotonic_ns'];end=sample['scan_end_monotonic_ns']
        require(r['begin_monotonic_ns']<=stamp<=end<=r['end_monotonic_ns']and (not stamps or stamp>stamps[-1]),'Invalid RSS sample time')
        require(end-stamp==sample['scan_duration_ns'],'RSS scan duration differs')
        seen=set()
        for row in sample['processes']:
            key=verify_row(row);before=stat_identity(row['raw_stat_before'])
            require(key in known and key not in seen and process_key(before)==key,'Sample PID/start ownership differs');seen.add(key)
            for field in ['VmRSS','VmHWM','VmSize','VmPTE','RssAnon','RssFile','RssShmem']:
                raw=row['raw_status_fields'].get(field)
                if raw is None:require(field+'_bytes'not in row,'Missing counter replaced by a value');continue
                match=re.fullmatch(r'(\d+)\s+kB',raw)
                require(match is not None and row[field+'_bytes']==int(match[1])*1024,'Proc status bytes arithmetic differs')
            if 'Threads'in row['raw_status_fields']:
                require(row['thread_count']==int(row['raw_status_fields']['Threads'])>0,'Native thread count differs')
        def summed(field):
            rows=sample['processes']
            return sum(x[field]for x in rows)if rows and all(field in x for x in rows)else None
        rss=summed('VmRSS_bytes');pte=summed('VmPTE_bytes')
        require(sample['sum_rss_bytes']==rss and sample['sum_pte_bytes']==pte,'Summed RSS/PT arithmetic differs')
        if rss is not None:values.append(rss)
        if pte is not None:pte_values.append(pte)
        stamps.append(stamp);durations.append(end-stamp)
        trace.append(dict(seconds=(stamp-r['begin_monotonic_ns'])/1e9,rss_bytes=rss))
    require(r['samples']==len(samples)and r['nonempty_samples']==len(values)and r['empty_samples']==len(samples)-len(values),
        'RSS sample counts differ')
    peak=max(values)if values else None;pte_peak=max(pte_values)if pte_values else None
    require(r['sampled_peak_sum_rss_bytes']==peak and r['sampled_peak_sum_pte_bytes']==pte_peak,'Sampled peak differs')
    if mode=='status':require(len(values)>=p['minimum_nonempty_samples']and peak>0,'Insufficient nonempty RSS samples')
    else:require(not samples and peak is None and pte_peak is None,'Unsampled control acquired RSS samples')
    intervals=[b-a for a,b in zip(stamps,stamps[1:])]
    require(r['mean_actual_interval_ms']==(sum(intervals)/len(intervals)/1e6 if intervals else None)and
        r['max_actual_interval_ms']==(max(intervals)/1e6 if intervals else None)and
        r['max_scan_ms']==(max(durations)/1e6 if durations else None)and
        r['total_scan_seconds']==sum(durations)/1e9 and
        r['elapsed_seconds']==(r['end_monotonic_ns']-r['begin_monotonic_ns'])/1e9,'RSS timing arithmetic differs')
    return dict(run=str(directory),manifest=r,manifest_binding=item(directory/'summary.json'),workload=w,
        rate_jobs_hour=rate,peak_rss_bytes=peak,trace=trace,allocator=allocator,sampling=mode)


def verify_boot(path,p,protocol_path,trial,purpose,verified=None):
    path=Path(path).resolve();root=path.parent;b=read(path)
    require(b['kind']=='rss_paper_boot_receipt'and b['purpose']==purpose and b['trial_id']==trial['id']and
        b['protocol']==item(protocol_path)and b['status']=='passed'and b['wrapper_exit_code']==0 and
        b['argv']==rules.argv(p,trial,root),'RSS boot receipt identity/invocation differs')
    require(read(root/'root-runtime.json')==b['root_runtime'],'Root owner differs from directly launched child')
    require(read(root/'invocation.json')==rules.transport_argv(p,root),'Actual transport invocation differs')
    transport=read(root/'guest/invocation.json')
    require(transport['argv']==rules.vm_argv(p,root)and transport['system']=='linux'and
        transport['cpus']==64 and transport['memory_gib']==128 and transport['owned_linux_rss']is True and
        transport['results_gib']==16 and transport['skip_summary']is True and
        transport['benchmark_disk']==p['inputs']['benchmark_disk']['path'],'Actual result-disk transport differs')
    require(b['cleanup']['status']=='already_gone','RSS owner required fallback cleanup')
    vm_path=root/'guest/vm/result.json';local_item(b['vm'],vm_path);v=read(vm_path)
    require(v['kind']=='owned_linux_rss_vm_trial'and v['status']=='passed'and v['guest_exit_code']==0 and
        v['launcher_exit_code']==0 and not v.get('forced_shutdown')and v['ownership_verified_before_workload']is True and
        v['root_runtime']==b['root_runtime']and v['qemu']==p['qemu']and v['expected_memory_gib']==128 and
        v['boot_timeout_seconds']==p['boot_timeout_seconds']and v['workload_timeout_seconds']==p['vm_timeout_seconds']and
        v['qemu_argv']==rules.qemu_argv(p,root)and v['guest_command']==rules.vm_command()and
        v['launch']==rules.vm_argv(p,root)[-4:],'Actual VM launch/topology/deadlines differ')
    require(v['started_unix']>=b['started_unix']and v['ended_unix']<=b['ended_unix'],'VM outside owned boot interval')
    from rss_execution_context import verify_saved
    verify_saved(v['execution_context'],p['context'])
    require(item(root/'guest/vm/serial.log')['sha256']==v['serial_sha256'],'VM serial changed')
    for name,kind in [('runtime_owner','owned_linux_rss_vm_runtime'),('launch_owner','owned_linux_rss_vm_launch')]:
        target=root/'guest/vm'/('runtime-owner.json'if name=='runtime_owner'else'launch-owner.json')
        local_item(v[name],target);owner=read(target)
        require(owner['kind']==kind and owner['root_runtime']==b['root_runtime']and b['root_runtime']in owner['lineage'],
            'VM owner lineage differs')
        require(owner['identity']['kernel_boot_id']==read(p['host_receipt']['path'])['kernel_boot_id'],'VM owner physical boot differs')
    launch=read(root/'guest/vm/launch-owner.json')
    require(launch['expected_qemu']==p['qemu']and launch['identity']['parent_pid']==launch['vm_runtime']['pid']and
        launch['identity']['process_group']==launch['identity']['pid']==launch['identity']['session'],'QEMU direct parent/session differs')
    q=v['qmp'];require(q['kvm']=={'enabled':True,'present':True}and q['memory']=={'base-memory':128*1024**3,'plugged-memory':0},'Actual KVM/memory differs')
    cpus=q['vcpus'];require(len(cpus)==64 and sorted(x['cpu-index']for x in cpus)==list(range(64))and
        len({x['thread-id']for x in cpus})==64,'Realized64-vCPU coverage differs')
    mapping=q['cpu_mapping'];host=read(p['host_receipt']['path'])
    require(len(mapping)==64 and mapping==v['cpu_mapping']and len({x['host_cpu']for x in mapping})==64 and
        sorted(x['vcpu']for x in mapping)==list(range(64))and all(x['host_cpu']in host['allowed_cpus']and
        x['verified_affinity']==[x['host_cpu']]and x['tid']==cpus[x['vcpu']]['thread-id']for x in mapping),
        'Distinct physical vCPU pinning differs')
    require([x['host_cpu']for x in mapping]==host['allowed_cpus'][:64],
        'Host pinning allocation changed from prospective preflight')
    for entry in v['artifacts']:
        key='kernel'if entry['path']==p['inputs']['kernel']['path']else'archive'if entry['path']==p['inputs']['archive']['path']else None
        require(key is not None and entry['sha256']==p['inputs'][key]['sha256'],'Boot product differs')
    require(len(v['artifacts'])==2,'Kernel/archive product binding missing')
    recovered=root/'guest/recovered';local_item(b['extraction'],recovered/'extraction.json');extraction=read(recovered/'extraction.json')
    require(extraction['image']==str(root/'guest/results.img'),'Foreign result image extraction')
    listed=set()
    for entry in extraction['files']:
        rel=Path(entry['path']);require(not rel.is_absolute()and'..'not in rel.parts and str(rel)not in listed,'Invalid extraction membership')
        listed.add(str(rel));target=recovered/rel
        require(not target.is_symlink()and target.stat().st_size==entry['bytes']and item(target)['sha256']==entry['sha256'],'Recovered raw bytes changed')
    actual={str(x.relative_to(recovered))for x in recovered.rglob('*')if x.is_file()and x.name!='extraction.json'}
    require(listed==actual,'Recovered file set changed')
    config=read(recovered/'config.json')
    require((root/'guest.sh').read_text()==rules.guest_script()and
        (recovered/'run.sh').read_text()==rules.guest_script(),'Guest shell payload differs')
    for key,value in dict(system='linux',workload=trial['workload'],threads=[64],cpus=64,repeats=1,
        order_offset=trial['order_offset'],memory_gib=128,interval_ms=20,smaps=False,full_descendants=True,
        results_gib=16,timeout=p['process_timeout_seconds'],vm_timeout=p['vm_timeout_seconds'],
        qmp_port=p['qmp_port'],boot_run_id=str(root),prepare_only=False).items():
        require(config[key]==value,'Guest config differs: '+key)
    for name in ['collect_rss.py','collect_rss_tree.py','collect_memory.py','run_memory_rss_guest.py']:
        require(item(recovered/name)['sha256']==p['helpers'][name]['sha256'],'Guest collector payload differs')
    guest=read(recovered/'guest-identity.json')
    require(guest['kind']=='linux_full_descendant_rss_guest'and guest['system']['system']=='Linux'and
        guest['guest_cpus']==64 and guest['allowed_cpus']==list(range(64)),'Actual guest Linux/CPU identity differs')
    results=recovered/'measurements';inputs=read(results/'inputs.json');post=read(results/'inputs-verified.json')
    require(inputs['preparation_outside_measurement']is True and post['status']=='passed'and
        post['workload']==trial['workload']and post['original_inputs_sha256']==item(results/'inputs.json')['sha256'],
        'Prepared input post-validation missing')
    require(len(inputs['files'])==1,'Input identity coverage differs')
    if trial['workload']=='psearchy':
        corpus=results/'corpus.jsonl';require(item(corpus)['sha256']==inputs['corpus_manifest']['sha256'],'Corpus manifest changed')
        entries=jsonlines(corpus);files=[x for x in entries if'sha256'in x]
        require(post['corpus_entries_verified']==len(entries)and inputs['corpus_file_count']==len(files)and
            inputs['corpus_bytes']==sum(x['bytes']for x in files)and inputs['index_lines']>0,'Corpus raw arithmetic differs')
    else:require(post['corpus_entries_verified']==0 and inputs['files'][0]['path']=='/root/800MB.txt'and inputs['files'][0]['bytes']>0,'Dedup input differs')
    allocators,modes=execution_order(0,trial['order_offset'],False)
    expected=[dict(output=f'measurements/{trial["workload"]}-{a}-64-{m}-r1',exit_status=0)for a in allocators for m in modes]
    require(read(results/'trials.json')==expected,'Missing or reordered four native processes')
    processes=[verify_process(recovered/row['output'],p,trial,a,m,guest['boot_id'])
        for row,(a,m)in zip(expected,[(a,m)for a in allocators for m in modes])]
    for process in processes:
        require(process['manifest']['boot_run_id']==str(root)and
            process['manifest']['sampler_allowed_guest_cpus']==list(range(64)),
            'Collector guest boot label/allowed CPUs differ')
    ordered=sorted(processes,key=lambda x:x['manifest']['begin_monotonic_ns'])
    require(ordered==processes and all(a['manifest']['end_monotonic_ns']<=b['manifest']['begin_monotonic_ns']
        for a,b in zip(processes,processes[1:])),'Native allocator processes overlap or differ from rotation')
    identities=dict(inputs_sha256=item(results/'inputs.json')['sha256'],
        binaries={a:next(x['manifest']['program']['sha256']for x in processes if x['allocator']==a)for a in rules.ALLOCATORS})
    ratios={a:next(x['rate_jobs_hour']for x in processes if x['allocator']==a and x['sampling']=='status')/
        next(x['rate_jobs_hour']for x in processes if x['allocator']==a and x['sampling']=='none')for a in rules.ALLOCATORS}
    if purpose=='functional':require(all(x>=p['overhead_minimum_ratio']for x in ratios.values()),'Functional sampling overhead gate failed; retain all runs')
    else:require(identities==p['functional_identities'][trial['workload']],'Evaluation binaries/prepared inputs differ from functional gate')
    return dict(receipt=b,guest_boot_id=guest['boot_id'],processes=processes,identities=identities,ratios=ratios,
        trial=trial,vm=v,binding=item(path))


def verify_protocol(path,verified=None):
    p=read(path);rules.verify_bindings(p,verified=verified)
    require(p['kind']=='rss_paper_matrix_protocol','Evaluation requires final RSS protocol')
    owned.check_item(p['template']);t=read(p['template']['path'])
    require(t['kind']=='rss_paper_matrix_template'and all(p[key]==value for key,value in t.items()if key!='kind'),
        'Frozen RSS protocol changed prospective template')
    owned.check_item(p['functional_matrix']);owned.check_item(p['functional_review'])
    functional=verify_matrix(p['functional_matrix']['path'],'functional',verified)
    require(functional['protocol']==p['template']and functional['workload_identities']==p['functional_identities']and
        functional['ended_unix']<=p['frozen_unix'],'Functional matrix identities/timing differ')
    review=read(p['functional_review']['path'])
    require(review.get('kind')=='rss_paper_functional_review'and review.get('status')=='accepted'and
        review['template']==p['template']and review['functional_matrix']==p['functional_matrix'],
        'Independent raw functional review differs')
    return p,{x['guest_boot_id']for x in functional['boots']}


def verify_matrix(path,purpose='evaluation',verified=None):
    path=Path(path).resolve();m=read(path);checked=set()if verified is None else verified
    require(m['kind']==EVIDENCE_TYPE and m['purpose']==purpose and m['status']=='complete','Require complete original RSS ledger')
    owned.check_item(m['protocol']);p=read(m['protocol']['path']);rules.verify_bindings(p,verified=checked)
    forbidden=set()
    if purpose=='evaluation':p,forbidden=verify_protocol(m['protocol']['path'],checked)
    else:require(p['kind']=='rss_paper_matrix_template','Functional matrix requires prospective template')
    expected=rules.trials(purpose)
    require(len(m['trials'])==len(expected)and[{k:row.get(k)for k in t}for row,t in zip(m['trials'],expected)]==expected,'RSS matrix dropped/relabelled slots')
    boots=[];ids=set();identities={}
    for row in m['trials']:
        require(row['status']=='passed'and len(row['attempts'])==1,'All RSS boots require exactly one passing original attempt')
        a=row['attempts'][0];output=path.parent/row['id']
        require(a['status']=='passed'and a['wrapper_exit_code']==0 and a['output']==str(output)and
            a['argv']==rules.argv(p,row,output),'Outer RSS attempt differs')
        local_item(a['boot'],output/'boot.json');boot=verify_boot(output/'boot.json',p,m['protocol']['path'],row,purpose,checked)
        b=boot['receipt'];require(b['root_runtime']==a['runtime_identity']and b['cleanup']==a['cleanup']and
            b['started_unix']==a['started_unix']and b['ended_unix']<=a['ended_unix'],'Outer root owner/timing differs')
        require(boot['guest_boot_id']not in ids|forbidden,'Repeated guest boot used as independent trial');ids.add(boot['guest_boot_id'])
        boundary=p['frozen_unix']if purpose=='evaluation'else p['prepared_unix']
        require(b['started_unix']>=boundary and b['ended_unix']<=m['ended_unix'],'Boot outside prospective freeze/matrix timing')
        boots.append(boot);identities[row['workload']]=boot['identities']
    invocations=[]
    for file in sorted((path.parent/'invocations').glob('*.json')):
        inv=read(file);require(inv['kind']=='rss_paper_matrix_invocation'and inv['purpose']==purpose and
            inv['requested_protocol']==m['protocol']['path']and inv.get('ended_unix')is not None,'Unterminated/foreign RSS invocation')
        invocations.append(dict(binding=item(file),manifest=inv))
    completed=[x for x in invocations if x['manifest']['status']=='complete']
    require(len(completed)==1 and completed[0]['manifest']['exit_code']==0 and
        completed[0]['manifest']['protocol']==m['protocol']and completed[0]['manifest']['ended_unix']>=m['ended_unix'],
        'One terminal successful outer invocation required')
    require(all(a['receipt']['ended_unix']<=b['receipt']['started_unix']for a,b in zip(boots,boots[1:])),
        'Independent RSS guest executions overlap or differ from prospective order')
    return dict(protocol=m['protocol'],boots=boots,workload_identities=identities,invocations=invocations,
        ended_unix=m['ended_unix'])


def summarize(matrix):
    verified=verify_matrix(matrix);points=[];manifests=[];overhead=[]
    for app in rules.APPS:
        boots=[b for b in verified['boots']if b['trial']['workload']==app]
        for allocator in rules.ALLOCATORS:
            sampled=[next(x for x in b['processes']if x['allocator']==allocator and x['sampling']=='status')for b in boots]
            values=[x['peak_rss_bytes']for x in sampled];ratios=[b['ratios'][allocator]for b in boots]
            ci=interval(ratios)
            require(ci[0]>=.95,'Evaluation sampling-overhead gate failed; no paper eligibility')
            samples=[dict(run=x['run'],value=x['peak_rss_bytes'],within_run_samples=[x['peak_rss_bytes']],
                guest_boot_id=b['guest_boot_id'],boot=b['binding'],trace=x['trace'])for x,b in zip(sampled,boots)]
            points.append(dict(workload=app+'-'+allocator,threads=64,metric='peak_rss',unit='bytes',trials=5,
                median=statistics.median(values),median_ci95=interval(values),independent_trials=samples))
            overhead.append(dict(workload=app,allocator=allocator,paired_boot_ratios=ratios,
                median=statistics.median(ratios),median_ci95=ci,minimum_required=.95,status='passed'))
    for boot in verified['boots']:
        for process in boot['processes']:
            manifests.append(dict(run=process['run'],manifest=process['manifest'],binding=process['manifest_binding'],boot=boot['binding']))
    return dict(kind='new_raw_measurement_summary',purpose='evaluation',family='rss',system='linux',
        evidence_type=EVIDENCE_TYPE,native_matrix=item(matrix),points=points,trial_manifests=manifests,
        overhead_gates=overhead,outer_invocations=verified['invocations'],method=rules.design()['statistics'],
        limitations=rules.design()['exclusions'])


def verify_report(report):
    owned.check_item(report['native_matrix'])
    require(summarize(report['native_matrix']['path'])==report,'RSS summary differs from complete raw matrix')
    return True


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--matrix',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();result=summarize(a.matrix)
    with a.output.open('x')as stream:json.dump(result,stream,indent=2);stream.write('\n')


if __name__=='__main__':main()
