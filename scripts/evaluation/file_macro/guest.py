"""Inside one VM. Use the identical ext2 snapshot and executables on both systems."""
import ctypes
import mmap
import os
from pathlib import Path
import socket
import struct
import subprocess as sp
import sys
import time


LOCAL_STREAM = Path('/app/local.so').is_file()


def clock():
    code = mmap.mmap(-1,4096,flags=mmap.MAP_PRIVATE|mmap.MAP_ANONYMOUS,
                     prot=mmap.PROT_READ|mmap.PROT_WRITE|mmap.PROT_EXEC)
    code.write(bytes.fromhex('0faee80f3148c1e2204809d0c3'))
    read = ctypes.CFUNCTYPE(ctypes.c_uint64)(ctypes.addressof(ctypes.c_char.from_buffer(code)))
    print('CLOCK_START')
    a, m = read(), time.monotonic_ns()
    time.sleep(1)
    print('CLOCK_END', read()-a, time.monotonic_ns()-m)
    code.close()


def binary(name, *args):
    preload = []
    if mode == 'diagnostic' and name != 'wrk':
        Path('/tmp/mapcounts').write_bytes(bytes(4096))
        preload = ['--preload','/app/mapping.so']
    if LOCAL_STREAM and name in ('apache2', 'wrk'):
        preload = ['--preload', '/app/local.so' + (':/app/mapping.so' if preload else '')]
    return ['/app/lib/ld-linux-x86-64.so.2','--library-path','/app/lib',*preload,'/app/'+name,*args]


def report():
    if mode == 'diagnostic':
        values = struct.unpack_from('5Q', Path('/tmp/mapcounts').read_bytes())
        print('MAP_COUNTS', *values)
        assert min(values[:4]) > 0


def apache(n, seconds):
    port = (9080 if mode == "diagnostic" else 8080) + n
    Path('/tmp/http.conf').write_text(f"""ServerRoot /app
ServerName localhost
Listen 127.0.0.1:{port}
LoadModule mpm_worker_module /app/mod_mpm_worker.so
LoadModule authz_core_module /app/mod_authz_core.so
ErrorLog /dev/stderr
LogLevel warn
PidFile /tmp/http.pid
DefaultRuntimeDir /tmp
User #65534
Group #65534
ServerLimit 1
StartServers 1
ThreadLimit {n}
ThreadsPerChild {n}
MaxRequestWorkers {n}
MinSpareThreads 1
MaxSpareThreads {n+1}
KeepAlive On
MaxKeepAliveRequests 0
EnableSendfile Off
EnableMMAP On
DocumentRoot /app/htdocs
<Directory /app/htdocs>
Require all granted
</Directory>
""")
    command = binary('apache2','-X','-f','/tmp/http.conf')
    if mode == 'profile':
        recorder = Profile(system, 'apache', n, command)
        server = recorder.proc
    else:
        server = sp.Popen(command)
    try:
        for attempt in range(100):
            if server.poll() is not None:
                raise RuntimeError('httpd exited')
            try:
                if LOCAL_STREAM:
                    client = socket.socket(socket.AF_UNIX)
                    client.settimeout(3)
                    client.connect(bytes([0]) + b'http' + struct.pack('>H', port))
                else:
                    client = socket.create_connection(('127.0.0.1',port), 3)
                break
            except OSError:
                time.sleep(.05)
        else:
            raise RuntimeError('httpd not listening')
        with client:
            client.sendall(b'GET /blob HTTP/1.0\r\nHost: localhost\r\n\r\n')
            raw = client.makefile('rb').read()
            assert b' 200 ' in raw[:20] and raw.split(b'\r\n\r\n',1)[1] == bytes(65536), raw[:300]
        sp.run(binary('wrk','-t10',f'-c{connections}','--timeout','5s',f'-d{seconds}s',f'http://127.0.0.1:{port}/blob'), check=True)
        assert server.poll() is None
        report()
    finally:
        if mode == 'profile':
            recorder.finish(server=True)
        elif server.poll() is None:
            server.terminate()
            try:
                server.wait(3)
            except sp.TimeoutExpired:
                server.kill()
                server.wait()


def leveldb(n, reads):
    command = binary('db_bench','--db=/data/db','--use_existing_db=1','--num=2000000',
                  '--open_files=64','--value_size=4096','--benchmarks=readrandom',f'--threads={n}',f'--reads={reads}')
    if mode == 'profile':
        Profile(system, 'leveldb', n, command).finish()
        return
    r = sp.run(command, stderr=sp.PIPE)
    if r.returncode:
        print(r.stderr[-500:])
        r.check_returncode()
    report()


system, count, mode, widths = sys.argv[1:]
scaling = mode.startswith('scale-')
if scaling:
    mode = mode.removeprefix('scale-')
    assert widths == count and LOCAL_STREAM and 15360 % int(count) == 0
connections = 400 if scaling else 100
print(os.uname(), os.cpu_count())
print('HTTP_TRANSPORT', 'unix' if LOCAL_STREAM else 'tcp')
os.sched_setaffinity(0, set(range(int(count))))
assert os.cpu_count() == len(os.sched_getaffinity(0)) == int(count)
assert Path('/proc/breakdown-counters').exists() == (mode == 'profile' and system == 'adv')
if mode == 'profile':
    from cpu_profile import Profile
    if system == 'linux':
        sp.run(['perf', '--version'], check=True)
if system == 'linux':
    sp.run(['/bin/busybox','ifconfig','lo','127.0.0.1','up'], check=True)
if mode != 'http':
    print('Warming tables')
    from concurrent.futures import ThreadPoolExecutor

    def warm(table):
        buf = bytearray(1024*1024)
        with table.open('rb', buffering=0) as f:
            while f.readinto(buf):
                pass
        return table.stat().st_size

    with ThreadPoolExecutor(8) as pool:
        size = sum(pool.map(warm, sorted(Path('/data/db').glob('*.ldb'))))
        assert size > 2**31
    print('Ready', size)
clock()
for n in map(int,widths.split(',')):
    if mode != 'db':
        print('BEGIN apache', n)
        apache(n, 3)
    if mode != 'http':
        print('BEGIN leveldb', n)
        leveldb(n, (15360 if scaling else 16384)//n)
if mode in ('measure', 'gate'):
    mode = 'diagnostic'
    for n in (1, 32):
        print('PROBE apache', n)
        apache(n, 2)
        print('PROBE leveldb', n)
        leveldb(n, 8192//n)
clock()
