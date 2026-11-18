#!/usr/bin/env python3
"""Run a breakdown guest using an isolated results disk and preserved kernel image.

Invoke inside QEMU's PID namespace (e.g. the development container) so the common
runner's QMP vCPU pinning is valid. The caller serializes timed VM use.
"""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--system', choices=['linux','adv','rw'], required=True)
    ap.add_argument('--output', type=Path, required=True)
    ap.add_argument('--iso', type=Path)
    ap.add_argument('--archive', type=Path)
    ap.add_argument('--kernel', type=Path)
    ap.add_argument('--benchmark-disk', type=Path, help='preserved workload/input disk; default is the shared artifact disk')
    ap.add_argument('--script', type=Path, required=True, help='guest shell script; collectors are /results/collector/')
    ap.add_argument('--payload-file', type=Path, action='append', default=[])
    ap.add_argument('--cpus', type=int, default=8)
    ap.add_argument('--memory-gib', type=int, default=64)
    ap.add_argument('--qmp-port', type=int, default=15351)
    ap.add_argument('--timeout', type=int, default=1200)
    ap.add_argument('--skip-summary', action='store_true', help='generic diagnostic payload: transport results without parsing breakdown epochs')
    a = ap.parse_args()
    root = Path(__file__).resolve().parents[2]
    output = a.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    payload = output/'payload'
    shutil.copytree(Path(__file__).resolve().parent, payload/'collector', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(a.script, payload/'run.sh')
    for path in a.payload_file:
        shutil.copy2(path, payload/path.name)
    image = output/'results.img'
    with image.open('xb') as f: f.truncate(2*1024**3)
    subprocess.run(['/usr/sbin/mkfs.ext2','-q','-F','-d',str(payload),str(image)],check=True)
    data = (a.benchmark_disk or root/'cortenmm-adv/test/build/bench_data.img').resolve()
    archive = a.archive or root/'cortenmm-adv/test/initramfs/build/artifact-initramfs.cpio.gz'
    env = dict(os.environ)
    if a.system=='linux':
        kernel = a.kernel or root/'environment/output/legacy-evidence/bzImage'
        env.update(ARTIFACT_INITRAMFS=str(archive),LINUX_KERNEL=str(kernel),BENCH_RESULTS_IMAGE=str(image),
                   QMP_PORT=str(a.qmp_port),QEMU=shutil.which('qemu-system-x86_64'))
        if a.benchmark_disk:
            env['BENCH_DATA_IMAGE'] = str(data)
        launch=['bash',str(root/'scripts/step_by_step_scripts/start_linux.sh'),str(a.cpus),str(a.memory_gib)]
        init=''
        device='/dev/vdb'
        artifacts=[kernel,archive]
    else:
        if not a.iso: ap.error('--iso required for Corten')
        launch=['qemu-system-x86_64','-enable-kvm','-cpu','host','-machine','q35,kernel-irqchip=split',
                '-smp',str(a.cpus),'-m',str(a.memory_gib)+'G','-no-reboot','-display','none',
                '-serial','stdio','-monitor','none','-nic','none','-qmp',
                f'tcp:127.0.0.1:{a.qmp_port},server=on,wait=off','-device','isa-debug-exit,iobase=0xf4,iosize=0x04',
                '-bios','/root/ovmf/release/OVMF.fd','-cdrom',str(a.iso.resolve())]
        for i,path in enumerate([root/'cortenmm-adv/test/build/ext2.img',root/'cortenmm-adv/test/build/exfat.img',data,image]):
            launch += ['-drive',f'if=none,format=raw,id=x{i},file={path}'+(',snapshot=on' if i<3 else ''),
                       '-device',f'virtio-blk-pci,drive=x{i},disable-legacy=on,disable-modern=off,num-queues=1']
        init=''
        device='/dev/vdd'
        artifacts=[a.iso.resolve()]
    command=init+f'mkdir -p /results && mount -t ext2 {device} /results && PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin sh /results/run.sh; rc=$?; sync; umount /results; test "$rc" = 0'
    argv=[sys.executable,str(root/'scripts/evaluation/run_vm.py'),'--output',str(output/'vm'),
          '--cwd',str(root),'--command',command,'--qmp-port',str(a.qmp_port),'--cpus',str(a.cpus),
          '--timeout',str(a.timeout),'--shutdown','poweroff -f','--quiet']
    for path in artifacts: argv+=['--artifact',str(path)]
    argv+=['--',*launch]
    (output/'invocation.json').write_text(json.dumps(dict(system=a.system,argv=argv,guest_script=str(a.script),
        cpus=a.cpus,memory_gib=a.memory_gib,benchmark_disk=str(data),
        skip_summary=a.skip_summary),indent=2)+'\n')
    rc=subprocess.run(argv,env=env).returncode
    extract=subprocess.run([sys.executable,str(root/'scripts/evaluation/results_disk.py'),'extract',str(image),str(output/'recovered')])
    parsed = 0
    if a.system != "linux" and extract.returncode == 0 and not a.skip_summary:
        from summarize_guest import summarize_guest
        parsed = summarize_guest(output, a.system)
    return rc or extract.returncode or parsed


if __name__=='__main__': raise SystemExit(main())
