#!/usr/bin/env bash
# Run inside the pinned development container. No mounts or root privileges needed.
set -euo pipefail
repo=$(cd "$(dirname "$0")/../.." && pwd)
output=${1:?Usage: build-smoke-initramfs.sh OUTPUT_DIRECTORY STATIC_BUSYBOX}
busybox=${2:?Provide a statically linked BusyBox binary}
mkdir -p "$output"
output=$(realpath "$output")
root="$output/root"
if [[ -e "$root" ]]; then
    echo "Refusing to overwrite $root" >&2
    exit 1
fi
mkdir -p "$root"/{bin,dev,proc,sys,tmp,test}
cp "$busybox" "$root/bin/busybox"
ln -s busybox "$root/bin/sh"
ln -s ../init "$root/bin/poweroff"
gcc -O2 -Wall -Wextra -Werror -static -pthread "$repo/scripts/evaluation/mm_smoke.c" -o "$root/test/mm_smoke"
gcc -O2 -Wall -Wextra -Werror -static "$repo/scripts/evaluation/clock_probe.c" -o "$root/test/clock_probe"
gcc -O2 -Wall -Wextra -Werror -static "$repo/scripts/evaluation/smoke_init.c" -o "$root/init"
if [[ -n ${3:-} ]]; then
    # Optional quick microbench payload. Record this compiler/runtime separately
    # from the recovered paper environment; it is intended for smoke diagnosis.
    mkdir -p "$root/test/scale"
    for app in mmap mmap_pf pf munmap_virt munmap; do
        gcc -O3 -static -pthread "$3/test/initramfs/src/apps/scale/$app.c" -o "$root/test/scale/$app"
    done
    sha256sum "$root"/test/scale/* > "$output/micro-binaries.sha256"
fi
(
    cd "$root"
    find . -print0 | LC_ALL=C sort -z | cpio --null -o --format=newc --owner=0:0 2>/dev/null | gzip -n > "$output/initramfs.cpio.gz"
)
sha256sum "$root/bin/busybox" "$root/init" "$root/test/mm_smoke" "$root/test/clock_probe" "$output/initramfs.cpio.gz" > "$output/SHA256SUMS"
gcc --version > "$output/compiler.txt"
echo "$output/initramfs.cpio.gz"
