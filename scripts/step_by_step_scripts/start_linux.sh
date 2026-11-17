#!/usr/bin/env bash
set -euo pipefail

# args: start_linux.sh [core_count] [mem_size]
# environment variables:
#   QMP_PORT: port for QEMU Machine Protocol (default: 9889)

CORE_COUNT=${1:-128}
MEM_SIZE=${2:-256}

SCRIPT_DIR=$(dirname "$(readlink -f "$0")")
IMG_SRC_DIR="$SCRIPT_DIR/../../cortenmm-adv/test"
INITRAMFS_PATH=${ARTIFACT_INITRAMFS:-$IMG_SRC_DIR/initramfs/build/artifact-initramfs.cpio.gz}
BENCH_IMG_PATH=${BENCH_DATA_IMAGE:-$IMG_SRC_DIR/build/bench_data.img}

if [ ! -f "$INITRAMFS_PATH" ] || [ ! -f "$BENCH_IMG_PATH" ]; then
    echo "Missing artifact archive or benchmark disk: $INITRAMFS_PATH; $BENCH_IMG_PATH" >&2
    echo "Build the archive with environment/build-initramfs.sh in the artifact environment." >&2
    exit 1
fi

LINUX_KERNEL=${LINUX_KERNEL:-/root/linux-6.13.8/bzImage}
QEMU=${QEMU:-/usr/local/qemu/bin/qemu-system-x86_64}
benchmark_cpu=host,migratable=off,-pcid,+x2apic
if [[ -n ${CORTEN_GUEST_TSC_HZ:-} ]]; then
    [[ $CORTEN_GUEST_TSC_HZ =~ ^[1-9][0-9]*$ ]] || {
        echo "CORTEN_GUEST_TSC_HZ must be a positive integer in Hz" >&2
        exit 2
    }
    benchmark_cpu+=",tsc-frequency=$CORTEN_GUEST_TSC_HZ"
fi
LINUX_CMDLINE=${LINUX_CMDLINE:-'console=ttyS0 rdinit=/usr/bin/busybox quiet mitigations=off hugepages=0 transparent_hugepage=never SHELL=/bin/sh LOGNAME=root HOME=/ USER=root PATH=/bin:/benchmark -- sh -l'}
test -f "$LINUX_KERNEL"
test -x "$QEMU"
RESULTS_ARGS=()
RSS_FIRMWARE_ARGS=()
if [[ -n ${RSS_LINUX_BIOS:-} || -n ${RSS_QEMU_DATA_DIR:-} ]]; then
    test -f "${RSS_LINUX_BIOS:-}"
    test -d "${RSS_QEMU_DATA_DIR:-}"
    RSS_FIRMWARE_ARGS=(-L "$RSS_QEMU_DATA_DIR" -bios "$RSS_LINUX_BIOS")
fi
if [[ -n ${BENCH_RESULTS_IMAGE:-} ]]; then
    test -f "$BENCH_RESULTS_IMAGE"
    RESULTS_ARGS=(-drive "if=none,format=raw,id=results,file=$BENCH_RESULTS_IMAGE" -device virtio-blk-pci,bus=pcie.0,addr=0x7,drive=results,serial=vbench_results,num-queues=1)
fi

exec "$QEMU" \
    "${RSS_FIRMWARE_ARGS[@]}" \
    --no-reboot \
    -smp $CORE_COUNT \
    -m ${MEM_SIZE}G \
    -machine q35,kernel-irqchip=split \
    -cpu "$benchmark_cpu" \
    --enable-kvm \
    -kernel "$LINUX_KERNEL" \
    -initrd "$INITRAMFS_PATH" \
    -drive "if=none,format=raw,id=x0,file=${BENCH_IMG_PATH},snapshot=on" \
    -device virtio-blk-pci,bus=pcie.0,addr=0x6,drive=x0,serial=vbench_data,disable-legacy=on,disable-modern=off,queue-size=64,num-queues=1,config-wce=off,request-merging=off,write-cache=off,backend_defaults=off,discard=off,event_idx=off,indirect_desc=off,ioeventfd=off,queue_reset=off \
    "${RESULTS_ARGS[@]}" \
    -append "$LINUX_CMDLINE" \
    -qmp tcp:127.0.0.1:${QMP_PORT-9889},server,nowait \
    -nic none \
    -nographic
