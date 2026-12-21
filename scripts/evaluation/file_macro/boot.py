"""Run one fresh file-workload guest from the benchmark image directory."""
import json
import os
from pathlib import Path
import re
import selectors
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


def run(system, count, output, args):
    check(system in ('linux', 'adv', 'rw', 'base', 'vpa') and count > 0, 'system or vCPU count')
    scaling = args[0].startswith('scale-')
    if scaling:
        args = [args[0].removeprefix('scale-'), *args[1:]]
        check(args[0] in ('control', 'profile') and args[1:] == [str(count)], 'matched width')
    check(len(args) == 2 and args[0] in ('http', 'db', 'gate', 'measure', 'diagnostic', 'control', 'profile'), 'mode')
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
        for i, img in enumerate(disks + ['app.img','blank.img' if args[0]=='http' else 'db.img']):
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
                        return
                raise TimeoutError('guest deadline')
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()


if __name__ == '__main__':
    run(sys.argv[1], int(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:])
