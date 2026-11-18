#!/usr/bin/env python3
"""Write a new source-only RSS plan. No build, VM, gate acceptance or freeze."""
import argparse
import json
from pathlib import Path
import rss_paper_protocol as rules


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();artifact=Path(__file__).resolve().parents[2]
    relative=args.output.resolve().relative_to(artifact)
    if relative.parts[0]!='.campaigns':parser.error('Use a new ignored .campaigns directory')
    args.output.mkdir(parents=True,exist_ok=False)
    plan=rules.design();plan.update(kind='rss_paper_source_plan',status='source_only_not_executed',
        helpers=rules.helpers(),required_before_freeze=[
            'Independent source review; actual host/input/build/container/active lease receipt.',
            'Two fresh native64-worker functional boots; four processes each; minimum10 status samples each.',
            'Both functional status/none throughput ratios >=0.95 for each workload/allocator.',
            'Independent raw functional review and immutable freeze before ten evaluation boots.',
            'No automatic retries. Every failed invocation and original raw byte retained.',
            'Retain all five paired ratios; two-sided95% bootstrap lower endpoint >=0.95 before paper use.'])
    (args.output/'plan.json').write_text(json.dumps(plan,indent=2)+'\n')
    print(json.dumps(dict(plan=str(args.output/'plan.json'),fresh_guests=10,fresh_process_runs=40,vm_executed=False)))


if __name__=='__main__':main()
