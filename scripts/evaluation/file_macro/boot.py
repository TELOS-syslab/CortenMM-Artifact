"""Run one fresh file-workload guest from the benchmark image directory."""
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qmp_journal import QMPJournal, require_frequency


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def configure(proc, path, output, count):
    deadline = time.monotonic() + 30
    while not path.exists():
        check(proc.poll() is None and time.monotonic() < deadline, 'QMP startup failed')
        time.sleep(.05)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(str(path))
        with sock.makefile('rwb') as f:
            q = QMPJournal(f, output/'qmp.json').execute
            q('qmp_capabilities')
            check(q('query-kvm')['enabled'], 'KVM unavailable')
            check(q('query-memory-size-summary')['base-memory'] == max(64, 2*count)*2**30, 'RAM')
            cpus = sorted(q('query-cpus-fast'), key=lambda c: c['cpu-index'])
            check([c['cpu-index'] for c in cpus] == list(range(count)), 'CPU topology')
            for i, cpu in enumerate(cpus):
                tid = cpu['thread-id']
                check(Path(f'/proc/{proc.pid}/task/{tid}').exists(), 'vCPU ownership')
                require_frequency(q('qom-get', {'path': cpu['qom-path'], 'property': 'tsc-frequency'}))
                os.sched_setaffinity(tid, {i})
                check(os.sched_getaffinity(tid) == {i}, 'pinning')
            q('cont')


def dedup_command(linux, count, allocator, app_device):
    setup = []
    if linux:
        data = '/benchmark/bin/vm_scale_bench_data'
        setup = ['(mountpoint -q /dev || mount -t devtmpfs devtmpfs /dev)',
                 f'(mountpoint -q {data} || mount -t ext2 /dev/vda {data})']
    clock = ("""python3 -Bu -c 'exec(open("/app/guest.py").read().split("system, count, mode, widths = sys.argv")[0]); """
             f'assert os.cpu_count() == {count}; '
             """assert os.stat("/benchmark/bin/vm_scale_bench_data/800MB.txt").st_size==805000000; clock()'""")
    workload = f'/test/corten_benchdedup.sh {allocator} {count}'
    return ' && '.join([*setup, 'mkdir /app', f'mount -t ext2 /dev/{app_device} /app',
                        clock, workload, clock]) + '; echo FILE_RC=$?\n'


def rss_command(app, repeat):
    data = '/benchmark/bin/vm_scale_bench_data'
    clock = ("""python3 -Bu -c 'exec(open("/app/guest.py").read().split("system, count, mode, widths = sys.argv")[0]); """
             """assert os.cpu_count() == 64; clock()'""")
    # The initramfs can auto-mount the third disk (RSS output) at the input path.
    steps = ['(mountpoint -q /dev || mount -t devtmpfs devtmpfs /dev)',
             f'(! mountpoint -q {data} || umount {data})', f'mount -t ext2 /dev/vda {data}',
             'mkdir /app /rss', 'mount -t ext2 /dev/vdb /app', 'mount -t ext2 /dev/vdc /rss',
             clock, f'python3 -Bu /rss/track_rss.py {app} {repeat}', clock, 'umount /rss']
    return ' && '.join(steps) + '; echo FILE_RC=$?\n'


def run(system, count, output, args):
    check(system in ('linux', 'adv', 'rw', 'base', 'vpa') and count > 0, 'system or vCPU count')
    dedup = args[0] == 'dedup'
    rss = args[0] == 'rss'
    if rss:
        check(system == 'linux' and count == 64 and len(args) == 3, 'RSS requires Linux and 64 vCPUs')
        _, app, repeat = args
        check(app in ('dedup', 'psearchy') and re.fullmatch('[0-5]', repeat), 'RSS application or round')
        args = ['rss', str(count)]
    if dedup:
        check(args[1:] in (['pt'], ['tc']), 'Dedup allocator')
        allocator = args[1]
        args = ['dedup', str(count)]
    scaling = args[0].startswith('scale-')
    if scaling:
        args = [args[0].removeprefix('scale-'), *args[1:]]
        check(args[0] in ('control', 'profile') and args[1:] == [str(count)], 'matched width')
    check(len(args) == 2 and args[0] in ('http', 'db', 'gate', 'measure', 'diagnostic', 'control', 'profile', 'dedup', 'rss'), 'mode')
    check(re.fullmatch(r'[1-9][0-9]*(,[1-9][0-9]*)*', args[1]), 'worker list')
    widths = list(map(int, args[1].split(',')))
    check(max(widths) <= count and len(set(widths)) == len(widths), 'workers')
    check(args[0] != 'profile' or system in ('linux', 'adv'), 'profile system')
    linux = system == 'linux'
    output.mkdir(parents=True)
    data = 'qemu/share/qemu'
    with tempfile.TemporaryDirectory() as tmp:
        socket_path = Path(tmp)/'qmp'
        cmd = ['qemu/bin/qemu-system-x86_64','-enable-kvm','-S','-no-reboot','-cpu',
               'host,migratable=no,+invtsc,+tsc,+x2apic,tsc-frequency=2250000000',
               '-machine','q35,kernel-irqchip=split','-smp',f'{count},sockets=1,cores={count},threads=1',
               '-m',f'{max(64,2*count)}G','-display','none','-serial','stdio','-monitor','none',
               '-nic','none','-qmp',f'unix:{socket_path},server=on,wait=off','-L',data]
        disks = []
        if linux:
            cmd += ['-bios',data+'/bios-256k.bin','-kernel','common/bzImage','-initrd',
                    'common/artifact-initramfs.cpio.gz','-append','console=ttyS0 rdinit=/usr/bin/busybox quiet '
                    'mitigations=off hugepages=0 transparent_hugepage=never SHELL=/bin/sh LOGNAME=root HOME=/ '
                    'USER=root PATH=/bin:/benchmark -- sh -l']
        else:
            cmd += ['-bios','OVMF.fd','-device','isa-debug-exit,iobase=0xf4,iosize=0x04',
                    '-cdrom','adv-profile.iso' if args[0] == 'profile' else system+'.iso']
            disks += ['common/ext2.img','common/exfat.img']
        dbdev = 'vdb' if linux else 'vdd'
        extras = (['common/benchmark-disk.img', 'app.img'] if dedup or rss else
                  ['app.img', 'blank.img' if args[0] == 'http' else 'db.img'])
        for i, img in enumerate(disks + extras):
            cmd += ['-drive',f'if=none,format=raw,id=d{i},file={img},snapshot=on',
                    '-device',f'virtio-blk-pci,drive=d{i},disable-legacy=on,disable-modern=off,num-queues=1']
        prepare = ['mkdir -p /data']
        mount_app = 'ln -s /benchmark/bin/vm_scale_bench_data /app'
        path = '/bin:/usr/bin:/sbin:/usr/sbin'
        finish = []
        if args[0] in ('profile', 'control'):
            disk = output/'profiles.img'
            subprocess.run(['/usr/sbin/mke2fs','-q','-t','ext2','-b','4096','-F',str(disk),'512M'],check=True)
            cmd += ['-drive',f'if=none,format=raw,id=profiles,file={disk}',
                    '-device','virtio-blk-pci,drive=profiles,disable-legacy=on,disable-modern=off,num-queues=1']
            resultdev = 'vdc' if linux else 'vde'
            appdev = 'vda' if linux else 'vdc'
            prepare = ['mkdir /profiles', f'mount -t ext2 /dev/{resultdev} /profiles', *prepare]
            mount_app = f'mkdir /app && mount -t ext2 /dev/{appdev} /app'
            path = '/usr/local/bin:' + path
            finish = ['sync', 'umount /profiles']
        guest = f'PATH={path} python3 -Bu guest.py {system} {count} ' + ('scale-' if scaling else '') + ' '.join(args)
        command = ' && '.join([*prepare, mount_app, f'mount -t ext2 /dev/{dbdev} /data',
                               'cd /app', guest, *finish]) + '; echo FILE_RC=$?\n'
        if dedup:
            command = dedup_command(linux, count, allocator, dbdev)
        if rss:
            source = Path(__file__).resolve().parents[1] / 'paper_rss'
            payload = Path(tmp) / 'rss'
            payload.mkdir()
            for name in ('track_rss.py', 'collect_rss_tree.py'):
                shutil.copy(source / name, payload)
            disk = output / 'rss.img'
            subprocess.run(['/usr/sbin/mke2fs', '-q', '-F', '-t', 'ext2', '-d', payload, disk, '32M'],
                           check=True)
            cmd += ['-drive', f'if=none,format=raw,id=rss,file={disk}',
                    '-device', 'virtio-blk-pci,drive=rss,disable-legacy=on,disable-modern=off,num-queues=1']
            command = rss_command(app, repeat)
        (output/'config.json').write_text(json.dumps([cmd, command]))
        with (output/'serial.log').open('wb') as log, (output/'stderr').open('wb') as err, selectors.DefaultSelector() as sel:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
            try:
                configure(proc, socket_path, output, count)
                sel.register(proc.stdout, selectors.EVENT_READ)
                raw = b''
                sent = False
                start = None
                clocks = []
                deadline = time.monotonic() + 600
                while time.monotonic() < deadline:
                    if not sel.select(1):
                        check(proc.poll() is None, 'early shutdown')
                        continue
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    now = time.monotonic_ns()
                    check(chunk, 'console closed')
                    log.write(chunk)
                    log.flush()
                    raw += chunk
                    if not sent and re.search(rb'(?:^|[\r\n])[^\r\n]*[~/#] # ?$', raw):
                        proc.stdin.write(command.encode())
                        proc.stdin.flush()
                        sent = True
                        deadline = time.monotonic() + 600
                    if start is None and b'CLOCK_START' in raw:
                        start = now
                    end = re.search(rb'CLOCK_END (\d+) (\d+)\r?\n', raw)
                    if end:
                        duration = now - start
                        cycles, ns = map(int, end.groups())
                        clocks.append([duration,cycles,ns])
                        (output/'clocks.json').write_text(json.dumps(clocks))
                        check(.99 <= cycles/(duration*2.25) <= 1.01 and .99 <= ns/duration <= 1.01, 'clock')
                        raw = raw[end.end():]
                        start = None
                    status = re.search(rb'(?m)^FILE_RC=(\d+)\r?\n', raw)
                    if status:
                        check(int(status[1]) == 0 and len(clocks) == 2, 'guest failure')
                        proc.stdin.write(b'poweroff -f\n')
                        proc.stdin.flush()
                        check(proc.wait(timeout=30) == (0 if linux else 33), 'shutdown')
                        (output/'exit').write_text(str(proc.returncode))
                        if rss:
                            subprocess.run(['/usr/sbin/debugfs', '-R', 'rdump /results .', 'rss.img'],
                                           cwd=output, check=True)
                            check((output / 'results').is_dir(), 'RSS results missing from guest disk')
                        return
                raise TimeoutError('guest deadline')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()


if __name__ == '__main__':
    run(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:])
