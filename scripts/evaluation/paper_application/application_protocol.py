"""Original application workload, launch counts, units and clock protocol."""
import json
import math
from pathlib import Path
import re
import statistics
from port_compare_protocol import item,check,read,require,validate_journal,validate_qmp,CPU_MODEL,FREQUENCY

COUNTS = (1, 2, 4, 8, 16, 32, 64, 128, 192, 256, 320, 384)

SYSTEMS = ('linux', 'corten-adv', 'corten-rw', 'corten-adv-vpa', 'corten-base')

FAMILIES = ('jvm', 'metis', 'dedup', 'psearchy')

FAILURE = re.compile(r'panicked at|kernel panic|panic:|assertion failed|OutOfMemoryError|Exception in thread|Segmentation fault|core dumped|pthread_create failed|mmap failed|setaffinity (?:err|failed)|No such file or directory|Input/output error', re.I)

TIMEOUTS = dict(boot=600, clock=60, workload=7200, shutdown=60)

def configurations():
    rows = []
    for family in FAMILIES:
        for system in SYSTEMS:
            allocators = ('pt', 'tc') if family in ('dedup', 'psearchy') and system in ('linux', 'corten-adv') else ('pt',) if family in ('dedup', 'psearchy') else (None,)
            for allocator in allocators:
                rows.append(dict(family=family, system=system, allocator=allocator))
    return rows

def command(job):
    family, n = job['family'], job['actual_workers']
    args = [str(n)] if job['allocator'] is None else [job['allocator'], str(n)]
    command='/test/corten_bench'+family+'.sh '+' '.join(args)
    if job['system']=='linux' and family in ('dedup','psearchy'):
        command='(mountpoint -q /dev || mount -t devtmpfs devtmpfs /dev) && (mountpoint -q /benchmark/bin/vm_scale_bench_data || mount -t ext2 /dev/vda /benchmark/bin/vm_scale_bench_data) && '+command
    return command

def jobs(functional=False):
    rows = []
    for repeat in ([None] if functional else range(1, 6)):
        # Qualify capacity first; these boots are excluded from measurements.
        counts = (384, 1) if functional else COUNTS[(repeat-1) % 12:]+COUNTS[:(repeat-1) % 12]
        for ci, n in enumerate(counts):
            configs = configurations()
            offset = 0 if functional else ((repeat-1)*3+ci) % len(configs)
            configs = configs[offset:]+configs[:offset]
            if not functional and repeat % 2 == 0:
                configs.reverse()
            for config in configs:
                suffix = config['family']+('-'+config['allocator'] if config['allocator'] else '')
                row = dict(config, id=(f'gate-{config["system"]}-n{n:03d}-{suffix}' if functional else f'r{repeat:02d}-{config["system"]}-n{n:03d}-{suffix}'),
                    repeat=repeat, guest_cpus=n, actual_workers=n, memory_gib=max(64, 2*n), status='planned')
                row['guest_command'] = command(row)
                rows.append(row)
    return rows

def native_metrics(text, job):
    """Strict adaptation of breakdown/paper_results native_metric; no WIP import."""
    text = text.replace('\r', '')
    require(not FAILURE.search(text), 'Native application failure')
    n, family = job['actual_workers'], job['family']
    if family == 'dedup':
        # The native program omits its final newline; the shell's END marker
        # therefore immediately follows the result. Do not change the payload
        # or accept arbitrary embedded markers in other output lines.
        text = re.sub(r'(?m)(^\[Result Summary\][ \t]*\d+,[ \t]*[0-9]+(?:\.[0-9]+)?)[ \t]*(?=\*\*\*TEST_END\*\*\*)',
                      r'\1\n', text)
    blocks = re.findall(r'^\*\*\*TEST_START\*\*\*:?[^\n]*\n([\s\S]*?)^\*\*\*TEST_END\*\*\*:?[^\n]*(?:\n|$)', text, re.M)
    expected = 5 if family == 'jvm' else 1
    require(len(blocks) == expected and len(re.findall(r'^\*\*\*TEST_START\*\*\*', text, re.M)) == expected and len(re.findall(r'^\*\*\*TEST_END\*\*\*', text, re.M)) == expected, 'Original native launch/block count differs')
    values = []
    for block in blocks:
        if family == 'jvm':
            counts = re.findall(r'^Using (\d+) threads$', block, re.M)
            matches = re.findall(r'^Time consumed:\s*(\d+)\s+ns$', block, re.M)
            require(counts == [str(n)] and len(matches) == 1, 'JVM exact worker/native result differs')
            value = int(matches[0]); unit = 'ns'; metric = value/1e6
        elif family == 'metis':
            matches = re.findall(r'^\s*(\d+),\s*(\d+)\s*$', block, re.M)
            require(len(matches) == 1 and matches[0][0] == str(n), 'Metis exact worker/native result differs')
            value = int(matches[0][1]); unit = 'ms'; metric = 60000/value if value else 0
        elif family == 'dedup':
            matches = re.findall(r'^\[Result Summary\]\s*(\d+),\s*([0-9]+(?:\.[0-9]+)?)\s*$', block, re.M)
            require(len(matches) == 1 and matches[0][0] == str(n), 'Dedup exact worker/native result differs')
            value = float(matches[0][1]); unit = 'jobs/hour'; metric = value/60
        else:
            headers = re.findall(r'^\s*(\d+):\s*[0-9.]+u\s+[0-9.]+s\s+[0-9.]+r.*?throughput:', block, re.M)
            matches = re.findall(r'^total throughput:\s*([0-9]+(?:\.[0-9]+)?)\s+jobs/hour\s*$', block, re.M)
            require(headers == [str(n)] and len(matches) == 1, 'Psearchy exact worker/native result differs')
            value = float(matches[0]); unit = 'jobs/hour'; metric = value/60
        require(math.isfinite(value) and value > 0 and math.isfinite(metric) and metric > 0, 'Nonpositive/nonfinite native result')
        values.append(dict(native_value=value, native_unit=unit, value=metric))
    if family in ('dedup', 'psearchy'):
        require(re.findall(r'^Using (ptmalloc|tcmalloc)$', text, re.M) == [('ptmalloc' if job['allocator'] == 'pt' else 'tcmalloc')], 'Native allocator selector differs')
    if family == 'psearchy':
        require(re.findall(r'^Created (\d+) directories in /benchmark/test_db$', text, re.M) == [str(n)], 'Psearchy setup count differs')
    return dict(family=family, actual_workers=n, allocator=job['allocator'], launches=values,
        boot_value=statistics.median(row['value'] for row in values), metric='latency' if family == 'jvm' else 'throughput',
        unit='ms' if family == 'jvm' else 'jobs/min', independent_unit='fresh guest boot',
        conversion='Unit/fixed-work reciprocal only; median of5original JVM launches within boot; no clock/worker scaling')


CLOCK_CODE = r'''import ctypes,json,mmap,os,sys,time
expected=__APP_EXPECTED_FILES__
actual={path:os.stat(path).st_size for path in sorted(expected)}
print("\n"+"APP_"+"INPUTS_NONCE_PHASE "+json.dumps(actual,sort_keys=True),flush=True)
cpus=dict(cpu_count=os.cpu_count(),affinity=sorted(os.sched_getaffinity(0)))
print("APP_"+"CPUS_NONCE_PHASE "+json.dumps(cpus,sort_keys=True),flush=True)
assert actual==expected
assert cpus==dict(cpu_count=WORKERS,affinity=list(range(WORKERS)))
code=mmap.mmap(-1,4096,flags=mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,prot=mmap.PROT_READ|mmap.PROT_WRITE|mmap.PROT_EXEC)
code.write(bytes.fromhex("0faee80f3148c1e2204809d0c3"))
read=ctypes.CFUNCTYPE(ctypes.c_uint64)(ctypes.addressof(ctypes.c_char.from_buffer(code)))
print("APP_"+"CLOCK_READY_NONCE_PHASE",flush=True)
assert sys.stdin.readline()=="APP_"+"CLOCK_GO_NONCE_PHASE\n"
print("APP_"+"CLOCK_START_NONCE_PHASE",flush=True)
mono=time.monotonic_ns();a=read()
time.sleep(1)
b=read();elapsed=time.monotonic_ns()-mono
print("APP_"+"CLOCK_END_NONCE_PHASE cycles="+str(b-a)+" monotonic_ns="+str(elapsed),flush=True)
code.close()
'''

def clock_code(protocol, job, nonce, phase):
    return CLOCK_CODE.replace('__APP_EXPECTED_FILES__', repr(protocol['guest_inputs']['files'])).replace('WORKERS', str(job['actual_workers'])).replace('NONCE', nonce).replace('PHASE', phase)

def clock_review(raw, journal, nonce, phase, protocol, workers):
    validate_journal(raw, journal)
    def one(pattern):
        found = list(re.finditer(pattern, raw)); require(len(found) == 1, 'Missing/duplicate clock/input marker'); return found[0]
    suffix = nonce.encode()+b'_'+phase.encode()
    inputs = one(rb'(?m)^APP_INPUTS_'+suffix+rb' ([^\r\n]+)\r*\n')
    require(json.loads(inputs[1]) == protocol['guest_inputs']['files'], 'Actual guest input file sizes differ')
    cpus = one(rb'(?m)^APP_CPUS_'+suffix+rb' ([^\r\n]+)\r*\n')
    observed = json.loads(cpus[1])
    require(type(observed.get('cpu_count')) is int and observed == dict(cpu_count=workers, affinity=list(range(workers))), 'Actual guest CPU count/affinity differs')
    ready = one(rb'(?m)^APP_CLOCK_READY_'+suffix+rb'\r*\n')
    first = one(rb'(?m)^APP_CLOCK_START_'+suffix+rb'\r*\n')
    last = one(rb'(?m)^APP_CLOCK_END_'+suffix+rb' cycles=(\d+) monotonic_ns=(\d+)\r*\n')
    require(inputs.end() <= cpus.start() < cpus.end() <= ready.start() < ready.end() <= first.start() < first.end() <= last.start(), 'Input/CPU/ready/clock order differs')
    def arrival(offset):
        return next(row['monotonic_ns'] for row in journal if row['offset'] < offset <= row['offset']+row['bytes'])
    # The numeric END report can take milliseconds to traverse the console.
    # Timestamp the first byte of each fixed marker prefix, not its payload.
    start_received = arrival(first.start()+1)
    end_received = arrival(last.start()+1)
    host_ns = end_received-start_received
    cycles, mono = int(last[1]), int(last[2])
    require(.98e9 <= host_ns <= 1.05e9 and cycles > 0 and mono > 0, 'Independent host interval failed')
    require(.99 <= cycles/(host_ns/1e9*FREQUENCY) <= 1.01, 'Raw TSC disagrees with host interval')
    require(.99 <= mono/host_ns <= 1.01 and .99 <= cycles/(mono/1e9*FREQUENCY) <= 1.01, 'Guest monotonic scale disagrees with host/TSC')
    return dict(tsc_cycles=cycles, guest_monotonic_ns=mono, host_interval_ns=host_ns, expected_tsc_hz=FREQUENCY,
                host_marker_edge='first byte of fixed START/END prefixes',
                start_receive_monotonic_ns=start_received, end_receive_monotonic_ns=end_received,
                start_line_delivery_ns=arrival(first.end())-start_received,
                end_report_delivery_ns=arrival(last.end())-end_received,
                scale_correction_applied=False)

FIRMWARE_POLICY = dict(linux='qemu-datadir/bios-256k.bin', corten='/root/ovmf/release/OVMF.fd')

IMAGE = '4b80967f7868b1fefbe7fb375db95b1360f8df54039a9e2c26976a2d49a71cd8'
QUALIFICATIONS = [
    'Cold qualified ordinary ADV/RW and two fixed ADV ablations identify their actual successful canonical/work/source builds; no Make or feature compilation occurs between guests.',
    'Original common payload, accepted scripts, native ELF/ISO members and canonical SDK bytes must pass direct comparisons before admission.',
    'Linux uses the unchanged recovered6.13.8 performance bzImage; original config/symbols remain unavailable; it is separate from memory diagnostics.',
    'Five original internal JVM launches produce one boot median; five independent boots per cell remain required.',
    'Native JVM16GiB heap/Metis1600MiB/Dedup800MB/Psearchy512MB/indexed source working sets and allocator commands remain unchanged.',
    'Actual2.25GHz TSC, guest monotonic time, native command status and host first-marker-byte arrival clock gates are checked before/after ROI; numeric report delivery is outside the host interval, with no timing correction.',
    'Original Linux PCID flag and all per-system native launch arguments are retained; no new Linux tuning is selected.',
    'Full inherited cgroup-v2 quotas/memory/cpusets and actual read-only PID1namespace/start-time/physicalboot facts are checked before/after guests.',
    'One immutable positive-parent authorization is recorded for each guest, allowing clean between-guest cooperative checkpoints.',
    'All48excluded functional boots and1440primary guests are required; new corrected attempts preserve old failures; no partial export, successful-value selection or context pooling.',
]

def helpers():
    return {name:item(Path(__file__).with_name(name)) for name in
            ('application_protocol.py','application_runtime.py','application_matrix.py','application_cgroup.py',
             'application_inputs.py','application_selection.py','owned_process.py','port_compare_protocol.py',
             'rss_execution_context.py','rss_owned_process.py','application_summary.py','summarize.py',
             'qualify_fresh_application_inputs.py','qualify_application_inputs.py')}
