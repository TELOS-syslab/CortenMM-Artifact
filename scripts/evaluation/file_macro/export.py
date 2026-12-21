"""Check complete boot logs, exporting ordinary timings separately from mapping probes."""
import csv
import json
from pathlib import Path
import re
import sys

WIDTHS = (1, 4, 8, 16, 32)
SYSTEMS = ('linux', 'adv', 'rw')


def order(items, repeat):
    pos = (repeat - 1) % len(items)
    return items[pos:] + items[:pos]


def check(ok, why):
    if not ok:
        raise ValueError(why)


def single(pattern, block):
    values = re.findall(pattern, block, re.M)
    check(len(values) == 1, f'Expected one {pattern}, found {values}')
    return values[0]


def verify_vm(path, cpus_expected=32):
    check(not (path/'stderr').read_bytes(), path)
    journal = json.loads((path/'qmp.json').read_text())
    commands = ['qmp_capabilities', 'query-kvm', 'query-memory-size-summary', 'query-cpus-fast']
    commands += ['qom-get'] * cpus_expected + ['cont']
    check([row['request']['execute'] for row in journal[1:]] == commands, path)
    values = []
    for i, row in enumerate(journal[1:], 1):
        reply, = [r for r in row['replies'] if 'event' not in r]
        check(row['request']['id'] == reply['id'] == i, path)
        values.append(reply['return'])
    check(values[1]['enabled'] and values[2]['base-memory'] == max(64, 2*cpus_expected) * 2**30, path)
    cpus = sorted(values[3], key=lambda cpu: cpu['cpu-index'])
    check([cpu['cpu-index'] for cpu in cpus] == list(range(cpus_expected)), path)
    for i, cpu in enumerate(cpus):
        check(journal[5+i]['request']['arguments'] ==
              {'path': cpu['qom-path'], 'property': 'tsc-frequency'}, path)
        check(values[4+i] == 2250000000, path)


def observations(path, system, repeat, cpu_mode=None, *, scale=None):
    count = scale if scale is not None else 32
    if scale is not None:
        check(cpu_mode in ('control', 'profile') and count > 0 and 15360 % count == 0, path)
    verify_vm(path, count)
    linux = system == 'linux'
    check((path/'exit').read_text() == ('0' if linux else '33'), path)
    serial = (path/'serial.log').read_bytes().decode(errors='replace').replace('\r','')
    check(single(r'^FILE_RC=(\d+)$', serial) == '0', path)
    check(not re.search('Socket errors|Non-2xx|panic|Traceback', serial, re.I), path)
    check(single(rf"^posix.uname_result\(.*?release='(.*?)'.*\) {count}$", serial) ==
          ('6.13.8' if linux else '5.13.0'), path)
    check(int(single(r'^Ready (\d+)$', serial)) > 2**31, path)
    clocks = json.loads((path/'clocks.json').read_text())
    check(len(clocks) == 2 and serial.count('CLOCK_START') == serial.count('CLOCK_END') == 2, path)
    markers = re.findall(r'^CLOCK_END (\d+) (\d+)$', serial, re.M)
    check([list(map(int, pair)) for pair in markers] == [c[1:] for c in clocks], path)
    for elapsed, cycles, ns in clocks:
        check(.99 <= cycles/(elapsed*2.25) <= 1.01 and .99 <= ns/elapsed <= 1.01, path)
    widths = order(WIDTHS, repeat) if repeat else (1, 32)
    if scale is not None:
        widths = (count,)
    cmd, shell = json.loads((path/'config.json').read_text())
    mode = cpu_mode or ('measure' if repeat else 'gate')
    if cpu_mode:
        check(cpu_mode in ('control', 'profile'), 'invalid collector mode')
        check(single(r'^HTTP_TRANSPORT (\w+)$', serial) == 'unix', path)
        check(('profiles.img' in ' '.join(cmd)) and 'umount /profiles' in shell, path)
    suffix = ' && sync' if cpu_mode else ';'
    if scale is not None:
        mode = "scale-" + mode
    check(f"guest.py {system} {count} {mode} {','.join(map(str,widths))}{suffix}" in shell, path)
    image = 'adv-profile.iso' if cpu_mode == 'profile' else system+'.iso'
    check(('common/bzImage' if linux else image) in cmd and f'{max(64,2*count)}G' in cmd, path)
    parts = re.split(r'^(BEGIN|PROBE) (\w+) (\d+)\n', serial, flags=re.M)[1:]
    expected = [(tag, app, str(n)) for tag, counts in [('BEGIN',widths),('PROBE',(1,32))]
                for n in counts for app in ('apache','leveldb')]
    if cpu_mode:
        expected = [item for item in expected if item[0] == 'BEGIN']
    check(len(parts) == 4*len(expected), path)
    rows = []
    for i, key in enumerate(expected):
        tag, app, n, block = parts[4*i:4*i+4]
        check((tag,app,n) == key, path)
        probe = tag == 'PROBE'
        if app == 'apache':
            duration = 2 if probe else 3
            check(f'Running {duration}s test' in block and f'10 threads and {400 if scale else 100} connections' in block, path)
            done, elapsed = single(r'^  (\d+) requests in ([.\d]+)s,', block)
            rate = float(single(r'^Requests/sec:\s+([.\d]+)$', block))
            # wrk includes the final worker join in its elapsed time and native rate.
            valid_duration = duration <= float(elapsed) <= duration+1 if scale else abs(float(elapsed)-duration) < .5
            check(valid_duration and abs(rate*float(elapsed)/int(done)-1) < .01, path)
            unit = 'requests/s'
        else:
            done, usec = single(r'^workers_done=(\d+) wall_us=(\d+)$', block)
            found, attempts = single(r'^readrandom .*\((\d+) of (\d+) found\)$', block)
            check(int(done) == (15360 if scale else 8192 if probe else 16384) == int(attempts)*int(n), path)
            check(0 < int(found) < int(attempts) and int(usec) > 0, path)
            rate, unit = int(done)*1e6/int(usec), 'lookups/s'
        row = dict(workload=app,system=system if linux else 'corten-'+system,
                   workers=int(n),repeat=repeat)
        if probe:
            maps, map_ns, unmaps, unmap_ns, blobs = map(int, single(
                r'^MAP_COUNTS (\d+) (\d+) (\d+) (\d+) (\d+)$', block))
            check(min(maps,map_ns,unmaps,unmap_ns) > 0, path)
            check(blobs >= int(done) if app == 'apache' else maps > int(done)//2, path)
            row.update(file_maps=maps,map_ns=map_ns,unmaps=unmaps,unmap_ns=unmap_ns)
        else:
            check('MAP_COUNTS' not in block and rate > 0, path)
            row.update(rate=rate,unit=unit)
        rows.append(row)
    return rows


def read_trials(root):
    sizes = {single(r'^Ready (\d+)$', p.read_text(errors='replace'))
             for p in root.glob('*/serial.log') if re.fullmatch(r'(gate|r[1-5])-(adv|rw|linux)', p.parent.name)}
    check(len(sizes) == 1, 'Mismatched SSTable inputs')
    transports = set()
    for system in SYSTEMS:
        for name in ['gate'] + [f'r{i}' for i in range(1, 6)]:
            serial = (root/f'{name}-{system}'/'serial.log').read_text(errors='replace')
            # The original TCP-only runner predates the transport marker.
            transport = single(r'^HTTP_TRANSPORT (tcp|unix)$', serial) if 'HTTP_TRANSPORT' in serial else 'tcp'
            transports.add(transport)
    check(len(transports) == 1, 'Mixed Apache transports')
    trials = []
    for system in SYSTEMS:
        observations(root/f'gate-{system}',system,0)
        for repeat in range(1,6):
            trials.extend(observations(root/f'r{repeat}-{system}',system,repeat))
    return trials, transports.pop()


def main(root, output):
    trials, transport = read_trials(root)
    output.mkdir(exist_ok=True,parents=True)
    (output/'http-transport.txt').write_text(transport + '\n')
    for name, probe in [('rates',False),('mapping',True)]:
        rows = [row for row in trials if ('file_maps' in row) == probe]
        with (output/f'file-{name}.csv').open('w',newline='') as f:
            writer = csv.DictWriter(f,list(rows[0]),lineterminator='\n')
            writer.writeheader()
            writer.writerows(rows)


if __name__ == '__main__':
    main(*map(Path,sys.argv[1:]))
