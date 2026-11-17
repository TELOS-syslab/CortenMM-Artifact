#!/usr/bin/env python3
"""All1440-or-nothing native results and a separately reviewed paper adapter."""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import application_protocol as rules
import application_matrix as matrix
from summarize import compare

EVIDENCE_TYPE='native_application_1440_canonical_inputs'
LEGACY_PAPER_ALIAS={'corten-adv-vpa':'corten-adv-dva'}
CURRENT_PAPER_ALIAS={'corten-adv-vpa':'adv-vpa','corten-base':'adv-base'}


def complete_ledger(path,protocol,purpose,protocol_binding,seen=None):
    path=Path(path).resolve();ledger=rules.read(path)
    rules.require(ledger['kind']=='application_ledger' and ledger['protocol']==protocol_binding and ledger['purpose']==purpose and ledger['status']=='complete','Require complete frozen ledger')
    matrix.verify_ledger(ledger,protocol,path.parent,require_complete=True)
    seen=seen if seen is not None else set()
    outputs=set();attempt_paths=set();referenced=set();records=[];previous=0
    for row in ledger['jobs']:
        attempt=row['attempts'][0];output=Path(attempt['output'])
        rules.require(sorted(x.name for x in output.parent.glob('attempt-*') if x.is_dir())==['attempt-0001'],'Extra hidden/retried attempt')
        rules.require(attempt['number']==1 and type(attempt['started_unix_ns'])is int and type(attempt['ended_unix_ns'])is int,'Malformed unique attempt bounds')
        record=matrix.verify_trial(attempt['result']['path'],protocol,row,purpose,protocol_binding)
        identity=(record['boot_id'],record['owned_qemu_pid'],rules.read(record['bindings']['owner']['path'])['process']['start_ticks'])
        serial_identity=('serial_nonce',record['nonce'])
        rules.require(identity not in seen and serial_identity not in seen and record['output'] not in outputs,'Guest identity/output/raw stream reused')
        seen.add(identity);seen.add(serial_identity);outputs.add(record['output']);attempt_paths.add(output.resolve())
        rules.require(previous<=attempt['started_unix_ns']<=record['started_unix_ns']<=record['ended_unix_ns']<=attempt['ended_unix_ns'],'Guests overlap or time bounds differ')
        previous=attempt['ended_unix_ns']
        if purpose=='evaluation':rules.require(record['started_unix_ns']>protocol['frozen_unix_ns'],'Primary guest predates protocol freeze')
        else:rules.require(record['started_unix_ns']>protocol['prepared_unix_ns'],'Gate predates template')
        argv=[protocol['interpreter']['path'],protocol['helpers']['application_runtime.py']['path'],'--protocol',protocol_binding['path'],'--purpose',purpose,'--job-id',row['id'],'--output',str(output),'--authority',record['authority']['path']]
        rules.require(attempt['argv']==argv,'Actual native runtime invocation differs')
        referenced.add(attempt['invocation']);records.append(record)
    actual={x.resolve() for x in path.parent.glob('jobs/*/attempt-*') if x.is_dir()}
    rules.require(actual==attempt_paths,'Unaccounted guest directory')
    declared=set(ledger['invocations']);rules.require(len(declared)==len(ledger['invocations']) and referenced<=declared,'Missing/duplicate invocation receipt')
    discovered={str(x.resolve()) for x in (path.parent/'invocations').glob('*/invocation.json')}
    rules.require(declared==discovered,'Hidden/unaccounted controller invocation')
    authorities=[]
    for name in sorted(declared):
        call=rules.read(name)
        rules.require(call['kind']=='application_invocation' and call['protocol']==protocol_binding and call['purpose']==purpose and call['status']=='passed' and call['after_inputs_verified']is True,'Failed/unclosed invocation cannot enter summary')
        declared_authorities=call['authorities']
        rules.require(len(declared_authorities)==len({x['path'] for x in declared_authorities}),'Duplicate per-guest authority')
        members=[r for r in records if r['authority'] in declared_authorities]
        rules.require(len(members)==len(declared_authorities),'Unused/missing per-guest authority')
        for binding in declared_authorities:
            rules.check(binding);authority=rules.read(binding['path'])
            rules.require(authority['invocation']==name and authority['protocol']==protocol_binding and authority['purpose']==purpose,'Per-guest authority/invocation identity differs')
            selected=[r['job']['id'] for r in members if r['authority']==binding]
            rules.require(len(selected)==1 and authority['job_ids']==selected,'Authority has missing/reordered/nonunique native guest')
        authorities.append(dict(receipt=rules.item(name),manifest=call))
    return records,authorities


def summarize(path):
    path=Path(path).resolve(strict=True);ledger=rules.read(path)
    protocol_binding=ledger['protocol'];rules.check(protocol_binding);protocol=rules.read(protocol_binding['path'])
    matrix.verify_protocol(protocol,current=False)
    rules.require(protocol['kind']=='application_protocol','Primary requires final protocol')
    template=rules.read(protocol['template']['path'])
    seen=set();gates,gate_invocations=complete_ledger(protocol['gates']['path'],template,'functional',protocol['template'],seen)
    rules.require(len(gates)==48 and all(r['ended_unix_ns']<protocol['frozen_unix_ns'] for r in gates),'All48pre-freeze canonical-product gates required')
    records,invocations=complete_ledger(path,protocol,'evaluation',protocol_binding,seen)
    rules.require(len(records)==1440,'Require all1440fresh guests')
    grouped=defaultdict(list)
    for record in records:
        job=record['job'];metric=record['native_metric'];value=metric['boot_value']
        rules.require(type(value) in (int,float) and math.isfinite(value) and value>0,'Nonfinite native boot value')
        grouped[(job['family'],job['system'],job['allocator'],job['actual_workers'])].append(dict(
            run=record['output'],repeat=job['repeat'],job_id=job['id'],value=value,within_run_samples=[row['value'] for row in metric['launches']],
            native_launches=metric['launches'],result=rules.item(Path(record['output'])/'result.json')))
    expected={(r['family'],r['system'],r['allocator'],n) for r in rules.configurations() for n in rules.COUNTS}
    rules.require(set(grouped)==expected and len(grouped)==288,'Missing system/family/allocator/worker cell')
    points=[]
    for (family,system,allocator,n),samples in sorted(grouped.items(),key=lambda x:tuple('' if a is None else str(a) for a in x[0])):
        rules.require(len(samples)==5 and {x['repeat'] for x in samples}==set(range(1,6)) and len({x['run'] for x in samples})==5,'Five independent fresh boots required per cell')
        point=dict(family=family,system=system,allocator=allocator,workload=family,threads=n,actual_workers=n,metric='latency' if family=='jvm' else 'throughput',unit='ms' if family=='jvm' else 'jobs/min',
            independent_unit='fresh guest boot',independent_trials=samples)
        point.update(compare([x['value'] for x in samples],None,point['metric'],5));points.append(point)
    return dict(schema_version=1,kind='application_complete_matrix_summary',purpose='evaluation',evidence_type=EVIDENCE_TYPE,
        ledger=rules.item(path),protocol=protocol_binding,functional_gates=protocol['gates'],fresh_guests=1440,excluded_functional_guests=48,cells=288,independent_trials_per_cell=5,
        points=points,invocations=invocations,gate_invocations=gate_invocations,qualifications=rules.QUALIFICATIONS,
        source_state_aliases=dict(LEGACY_PAPER_ALIAS),current_paper_aliases=dict(CURRENT_PAPER_ALIAS),alias_scope='Legacy DVA key and current adv-vpa key denote explicitly feature-proven VPA-only state; native source identity remains corten-adv-vpa',
        aggregate_gain_exported=False,clock_scale_correction_applied=False)


def verify_report(report):
    rules.require(report.get('kind')=='application_complete_matrix_summary'and report.get('purpose')=='evaluation'and
        report.get('evidence_type')==EVIDENCE_TYPE,'Require complete typed AppV6 native evaluation parent')
    rules.require(report==summarize(report['ledger']['path']),'Report differs from complete independently revalidated raw matrix')
    return True


def _paper_reports(report,summary_binding):
    """Form views of an already verified complete matrix; no public bypass."""
    groups=defaultdict(list)
    for point in report['points']:
        system=CURRENT_PAPER_ALIAS.get(point['system'],point['system'])
        if point['allocator'] and point['system'] not in CURRENT_PAPER_ALIAS:system+='-'+point['allocator']
        groups[(point['family'],system)].append(point)
    return [dict(schema_version=1,kind='new_raw_measurement_summary',purpose='evaluation',evidence_type=EVIDENCE_TYPE,
        family=family,system=system,points=points,complete_application_summary=summary_binding,qualifications=rules.QUALIFICATIONS,
        adapter_scope='Dedicated application1440 validator; generic parse_measurements is ineligible; complete raw matrix replay required at load and render') for (family,system),points in sorted(groups.items())]


def paper_reports(report,summary_binding):
    verify_report(report)
    return _paper_reports(report,summary_binding)


def verify_paper_reports(reports):
    """Revalidate each complete matrix once in this call, then every view.

    The cache is created here and cannot be supplied by an input report. A new
    load/render call always replays the complete raw matrix again.
    """
    verified={};errors=[]
    for report in reports:
        try:
            rules.require(report.get('kind')=='new_raw_measurement_summary'and report.get('purpose')=='evaluation'and
                report.get('evidence_type')==EVIDENCE_TYPE,'Require typed AppV6 paper view')
            binding=report['complete_application_summary'];rules.check(binding)
            key=(binding['path'],binding['bytes'])
            if key not in verified:
                parent=rules.read(binding['path']);verify_report(parent)
                verified[key]=_paper_reports(parent,binding)
            rules.require(report in verified[key],'Paper adapter differs from complete strict native evidence')
            errors.append(None)
        except (OSError,ValueError,KeyError,TypeError,IndexError) as error:
            errors.append(str(error))
    return errors


def verify_paper_report(report):
    error=verify_paper_reports([report])[0]
    rules.require(error is None,error)
    return True


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('ledger',type=Path);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--paper-directory',type=Path);a=p.parse_args();report=summarize(a.ledger)
    with a.output.open('x') as stream:json.dump(report,stream,indent=2);stream.write('\n')
    if a.paper_directory:
        a.paper_directory.mkdir(parents=True,exist_ok=False)
        for row in paper_reports(report,rules.item(a.output)):
            with (a.paper_directory/(row['family']+'-'+row['system']+'.json')).open('x') as stream:json.dump(row,stream,indent=2);stream.write('\n')
    print('Accepted1440fresh guests/288cells; no partial numerical export')


if __name__=='__main__':main()
