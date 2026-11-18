#!/usr/bin/env python3
"""Validate every exported Corten epoch from a results-disk guest run."""
import argparse
import json
from pathlib import Path
from account import account, artifact
from corten_aggregate import summarize
from corten_events import normalize


def summarize_guest(run, system):
    recovered=run/'recovered'
    failures=[]
    summaries=[]
    for raw in sorted(recovered.rglob('events.raw.jsonl')):
        relative=raw.parent.relative_to(recovered)
        dest=run/'parsed'/relative
        dest.mkdir(parents=True,exist_ok=False)
        trial=raw.parent/'trial.json'
        metadata=json.loads(trial.read_text()) if trial.exists() else {}
        metadata.update(system='corten-'+system,run_id=run.name+'/'+str(relative),
                        workload_id=metadata.get('workload_id',raw.parent.name),
                        vm_result=artifact(run/'vm/result.json','json'))
        argv=raw.parent/'command.argv0'
        if argv.exists():metadata['command']=argv.read_bytes().decode().rstrip('\0').split('\0')
        status=raw.parent/'exit_status'
        metadata['workload_exit_status']=int(status.read_text()) if status.exists() else None
        text=raw.read_text()
        if json.loads(text.splitlines()[0]).get('type')=='aggregate_header':
            result=summarize(text,metadata)
        else:
            meta,events=normalize(text,metadata)
            result=account(meta,events)
        if metadata['workload_exit_status']!=0:
            result['invalid_reasons'].append('workload failed or exit status missing')
            result['validity']='invalid'
        result['raw_artifacts']=[artifact(p,'raw') for p in sorted(raw.parent.iterdir()) if p.is_file()]
        result['parser_sources']=[artifact(Path(__file__).resolve().with_name(p),'python')
                                  for p in ['summarize_guest.py','account.py','corten_aggregate.py','corten_events.py']]
        (dest/'summary.json').write_text(json.dumps(result,indent=2)+'\n')
        summaries.append(dict(path=str(dest/'summary.json'),validity=result['validity'],
                              accounting=result['accounting'],invalid_reasons=result['invalid_reasons']))
        if result['validity']!='valid':failures.append(str(relative))
    report=dict(summaries=summaries,failures=failures)
    (run/'breakdown-validation.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))
    return 2 if failures else 0


if __name__=='__main__':
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('run',type=Path)
    ap.add_argument('--system',choices=['adv','rw'],required=True)
    a=ap.parse_args()
    raise SystemExit(summarize_guest(a.run,a.system))
