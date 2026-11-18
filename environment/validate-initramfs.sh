#!/usr/bin/env bash
# Run in the build container against retained rootfs staging; no VM is started.
set -euo pipefail
output_dir=${1:?Usage: validate-initramfs.sh OUTPUT_DIRECTORY}
rootfs=$(cat "$output_dir/rootfs.path")
gzip -t "$output_dir/artifact-initramfs.cpio.gz"
chroot "$rootfs" /bin/busybox true
chroot "$rootfs" /bin/bash --version
chroot "$rootfs" /bin/python3 -c 'import json, subprocess, pathlib; print("Python runtime imports passed")'
chroot "$rootfs" /bin/perf version
for diagnostic in mm_smoke clock_probe memory_probe; do
    test -x "$rootfs/test/$diagnostic"
    if readelf -l "$rootfs/test/$diagnostic" | grep -q INTERP; then
        echo "$diagnostic unexpectedly requires a dynamic interpreter" >&2
        exit 1
    fi
done
test -x "$rootfs/opt/breakdown/controls"
for collector in collect_memory.py collect_rss.py; do
    cmp "$(dirname "$0")/../scripts/evaluation/$collector" "$rootfs/opt/evaluation/$collector"
done
printf 'Guest archive staging checks passed; boot validation is separate.\n'
