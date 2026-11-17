"""Export application tables only from a complete strict hash-free native summary."""
import argparse
import csv
import json
import math
from pathlib import Path
import sys


def write(path,rows):
    with path.open('x',newline='') as stream:
        w=csv.DictWriter(stream,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--helpers',type=Path,required=True)
    p.add_argument('--matrix',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    helper=a.helpers.resolve()
    # This export is not a route back into the legacy hash-generating helpers.
    for name in ['application_summary.py','application_matrix.py','application_protocol.py']:
        text=(helper/name).read_text();assert 'import hashlib' not in text and '.hexdigest(' not in text
    sys.path.insert(0,str(helper));import application_summary as native
    report=native.summarize(a.matrix)
    assert report['fresh_guests']==1440 and report['excluded_functional_guests']==48 and len(report['points'])==288
    rows=[];summary=[]
    for point in report['points']:
        common=dict(family=point['family'],system=point['system'],allocator=point['allocator'] or '',workers=point['actual_workers'])
        samples=point['independent_trials'];assert len(samples)==5 and sorted(s['repeat'] for s in samples)==list(range(1,6))
        for sample in samples:
            launches=sample['native_launches'];assert len(launches)==(5 if point['family']=='jvm' else 1)
            assert all(math.isfinite(x['value']) and x['value']>0 for x in launches)
            assert len({x['native_unit'] for x in launches})==1
            rows.append(dict(common,repeat=sample['repeat'],value=sample['value'],unit=point['unit'],
                             launch_values=json.dumps([x['value'] for x in launches]),
                             native_values=json.dumps([x['native_value'] for x in launches]),native_unit=launches[0]['native_unit']))
        summary.append(dict(common,independent_boots=5,unit=point['unit'],median_value=point['median'],
                            minimum_value=point['minimum'],maximum_value=point['maximum'],
                            ci95_low_value=point['median_ci95'][0],ci95_high_value=point['median_ci95'][1]))
    assert len(rows)==1440 and len(summary)==288
    a.output.mkdir(exist_ok=False)
    write(a.output/'application-trials.csv',rows);write(a.output/'application-summary.csv',summary)
    print('Exported all1440native boot values/288five-boot cells after strict raw replay; JVM launches remain within-boot samples')


if __name__=='__main__':main()
