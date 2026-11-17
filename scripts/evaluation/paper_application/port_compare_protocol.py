"""Original normalized-comparison shape, native decoder and clock rules."""
import json
import math
from pathlib import Path
import re
import statistics

FREQUENCY = 2250000000

CPU_MODEL = 'host,migratable=no,+invtsc,+tsc,+x2apic,tsc-frequency=2250000000'

CASES = [('mmap-low', 'MMAP UNFIXED', '/test/scale/mmap unfixed {n}'),
         ('mmap-high', 'MMAP FIXED HIGH_CONTENTION', '/test/scale/mmap fixed 1 {n}'),
         ('mmap-pf-low', 'MMAP_PF UNFIXED', '/test/scale/mmap_pf unfixed {n}'),
         ('mmap-pf-high', 'MMAP_PF FIXED HIGH_CONTENTION', '/test/scale/mmap_pf fixed 1 {n}'),
         ('pf-low', 'PF LOW_CONTENTION', '/test/scale/pf 0 {n}'),
         ('pf-high', 'PF HIGH_CONTENTION', '/test/scale/pf 1 {n}'),
         ('munmap-virt-low', 'MUNMAP_VIRT LOW_CONTENTION', '/test/scale/munmap_virt 0 {n}'),
         ('munmap-virt-high', 'MUNMAP_VIRT HIGH_CONTENTION', '/test/scale/munmap_virt 1 {n}'),
         ('munmap-low', 'MUNMAP LOW_CONTENTION', '/test/scale/munmap 0 {n}'),
         ('munmap-high', 'MUNMAP HIGH_CONTENTION', '/test/scale/munmap 1 {n}')]

FAILURE = re.compile(r'panicked at|kernel panic|panic:|assertion failed|Incorrect number of (?:requests|runs)|pthread_create failed|mmap failed|munmap failed|setaffinity (?:err|failed)', re.I)

CLOCK_CODE = '''import ctypes,mmap,time
code=mmap.mmap(-1,4096,flags=mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,prot=mmap.PROT_READ|mmap.PROT_WRITE|mmap.PROT_EXEC)
code.write(bytes.fromhex("0faee80f3148c1e2204809d0c3"))
read=ctypes.CFUNCTYPE(ctypes.c_uint64)(ctypes.addressof(ctypes.c_char.from_buffer(code)))
print("PCLOCK_START_NONCE",flush=True)
a=read()
time.sleep(1)
b=read()
print("PCLOCK_END_NONCE cycles="+str(b-a),flush=True)
code.close()
'''

def require(condition, message):
    if not condition:
        raise ValueError(message)

def read(path):
    return json.loads(Path(path).read_text())

def trials():
    jobs = []
    counts = (1, 8, 64, 384)
    for repeat in range(1, 6):
        shifted = counts[(repeat-1) % 4:] + counts[:(repeat-1) % 4]
        for n_index, count in enumerate(shifted):
            for case_index, (case, header, command) in enumerate(CASES):
                variants = ('adv', 'rw') if (repeat+n_index+case_index) % 2 else ('rw', 'adv')
                for variant in variants:
                    pair = f'r{repeat:02d}-{variant}-n{count:03d}-{case}'
                    states = ('ported', 'final') if (repeat+n_index+case_index) % 2 else ('final', 'ported')
                    for state in states:
                        jobs.append({'id': pair+'-'+state, 'pair_id': pair, 'repeat': repeat,
                                     'system': state+'-'+variant, 'state': state, 'variant': variant,
                                     'guest_cpus': count, 'actual_workers': count, 'memory_gib': max(64, 2*count),
                                     'case': case, 'expected_header': header, 'guest_command': command.format(n=count),
                                     'status': 'planned'})
    return jobs

def gate_jobs():
    jobs = []
    for system in ('ported-adv', 'final-adv', 'ported-rw', 'final-rw'):
        for n in (1, 384):
            for case, header, command in CASES:
                jobs.append({'id': f'gate-{system}-n{n:03d}-{case}', 'system': system,
                             'state': system.split('-')[0], 'variant': system.split('-')[1],
                             'guest_cpus': n, 'actual_workers': n, 'memory_gib': max(64, 2*n),
                             'case': case, 'expected_header': header, 'guest_command': command.format(n=n),
                             'status': 'planned'})
    return jobs

def parse_micro(raw, job):
    require(not FAILURE.search(raw), 'Native failure marker')
    headers = re.findall(r'^\s*\*\*\*([^\r\n*]+)\*\*\*\s*$', raw, re.M)
    counts = re.findall(r'<#\)\<\+\< RESULTS of (\d+) threads >\+>\(#>', raw)
    latencies = re.findall(r'^\s*Avg Lat \(ns\):([^\r\n]*)\r*$', raw, re.M)
    require(headers == [job['expected_header']], 'Require one exact workload header')
    require(counts == [str(job['actual_workers'])], 'Actual worker result differs')
    require(len(latencies) == 1 and re.fullmatch(r'(?:\s+\d+){32}\s*', latencies[0]), 'Require exactly32 native integer positions')
    values = list(map(int, latencies[0].split()))
    require(all(value > 0 for value in values), 'Nonpositive native position')
    return values

def validate_journal(raw, journal):
    end, last = 0, -1
    for row in journal:
        require(row['offset'] == end and row['bytes'] > 0 and row['monotonic_ns'] > last, 'Incomplete/nonmonotonic receive journal')
        end += row['bytes']; last = row['monotonic_ns']
    require(end == len(raw), 'Receive journal does not cover raw bytes')

def clock_review(raw, journal, nonce):
    validate_journal(raw, journal)
    def marker(pattern):
        rows = list(re.finditer(pattern, raw))
        require(len(rows) == 1, 'Missing/duplicate clock marker')
        return rows[0]
    first = marker(rb'(?m)^PCLOCK_START_'+nonce.encode()+rb'\r*\n')
    last = marker(rb'(?m)^PCLOCK_END_'+nonce.encode()+rb' cycles=(\d+)\r*\n')
    require(first.end() <= last.start(), 'Clock marker order')
    def arrived(offset):
        return next(row['monotonic_ns'] for row in journal if row['offset'] < offset <= row['offset']+row['bytes'])
    seconds = (arrived(last.end())-arrived(first.end()))/1e9
    cycles = int(last.group(1))
    require(.98 <= seconds <= 1.05, 'Host clock interval outside fixed gate')
    ratio = cycles/(seconds*FREQUENCY)
    require(.99 <= ratio <= 1.01, 'Raw guest TSC/host interval differs from2.25GHz')
    return {'cycles': cycles, 'host_seconds': seconds, 'frequency_ratio': ratio, 'expected_hz': FREQUENCY}

def validate_qmp(record, job, host):
    require(record['kvm']['enabled'] and record['kvm']['present'], 'KVM is not realized')
    require(record['memory']['base-memory'] == job['memory_gib']*1024**3, 'Actual guest RAM differs')
    rows = record['vcpus']
    require(len(rows) == job['guest_cpus'] and [row['vcpu']['cpu-index'] for row in rows] == list(range(job['guest_cpus'])), 'Actual CPUs differ')
    require(len({row['vcpu']['thread-id'] for row in rows}) == len(rows), 'Duplicate QMP vCPU threads')
    for index, row in enumerate(rows):
        require(row['actual_tsc_hz'] == FREQUENCY, 'Actual QMP TSC frequency differs')
        require(row['host_cpu'] == host['allowed_cpus'][index] and row['verified_affinity'] == [row['host_cpu']], 'Actual host CPU pin differs')

def paired_statistics(pairs):
    import random
    require(len(pairs) == 5, 'Require every direct paired repeat')
    ratios = []
    for pair in pairs:
        require(set(pair) == {'ported', 'final'}, 'Missing source state in pair')
        require(all(len(values) == 32 and all(type(value) is int and value > 0 for value in values)
                    for values in pair.values()), 'Paired positions must have32 positive integers')
        a = statistics.mean(pair['ported'][-16:]); b = statistics.mean(pair['final'][-16:])
        require(a > 0 and b > 0, 'Invalid paired latency')
        ratios.append(a/b)
    logs = [math.log(value) for value in ratios]
    rng = random.Random(0)
    estimates = sorted(math.exp(statistics.median(rng.choices(logs, k=5))) for _ in range(10000))
    low, high = estimates[249], estimates[9749]
    return {'direct_ratios': ratios, 'median_gain': math.exp(statistics.median(logs)),
            'minimum': min(ratios), 'maximum': max(ratios), 'paired_bootstrap_interval': [low, high],
            'status': 'supported_gain' if low > 1 else 'supported_regression' if high < 1 else 'inconclusive',
            'qualification': 'exploratory descriptive paired screen; no chained incremental ratios'}


def item(path):
    path=Path(path).resolve(strict=True)
    return dict(path=str(path),bytes=path.stat().st_size)


def check(bound):
    require(item(bound['path'])==bound,'Bound input metadata changed: '+bound['path'])
