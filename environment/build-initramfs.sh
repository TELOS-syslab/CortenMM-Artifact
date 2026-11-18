#!/usr/bin/env bash
# Run inside the reconstructed image. Outputs are separate from kernel caches.
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo_dir=$(dirname "$script_dir")
kernel_dir=$(realpath "${1:-$repo_dir/cortenmm-adv}")
output_dir=$(realpath -m "${2:-$kernel_dir/test/initramfs/build}")
legacy_runtime=${CORTEN_LEGACY_RUNTIME:-/opt/corten-legacy}
benchmark=/root/mm-scalability-benchmark
mkdir -p "$output_dir"
source_dir="$kernel_dir/test/initramfs/src/apps"
test -d "$source_dir/scale"
test -x "$legacy_runtime/bin/python3"

for package in busybox jdk21_headless lmbench micro; do
    nix-build "$script_dir/nix" --argstr artifactSource "$source_dir" \
        -A "$package" --out-link "$output_dir/$package"
done
rootfs=$(mktemp -d "$output_dir/rootfs.XXXXXX")
# Keep staging on failure for diagnosis; successful builds retain it for inspection.
mkdir -p "$rootfs"/{dev,etc,root,usr/bin,usr/sbin,usr/lib,usr/lib64,tmp,var,proc,sys,opt,test,benchmark/bin,ext2,exfat,nix/store}
ln -s usr/bin "$rootfs/bin"
ln -s usr/sbin "$rootfs/sbin"
ln -s usr/lib "$rootfs/lib"
ln -s usr/lib64 "$rootfs/lib64"
chmod 1777 "$rootfs/tmp"
while IFS= read -r store_path; do
    cp -a "$store_path" "$rootfs/nix/store/"
done < <(nix-store --query --requisites "$(readlink -f "$output_dir/busybox")" "$(readlink -f "$output_dir/jdk21_headless")" "$(readlink -f "$output_dir/lmbench")" | sort -u)
cp -a "$output_dir/busybox/bin/." "$rootfs/usr/bin/"
ln -s "$(readlink -f "$output_dir/jdk21_headless")" "$rootfs/usr/lib/jvm"
cp -a "$output_dir/micro/." "$rootfs/test/"
mkdir -p "$rootfs/benchmark/bin/lmbench"
cp -a "$output_dir/lmbench/bin/." "$rootfs/benchmark/bin/lmbench/"
cp "$output_dir/lmbench/bin/hello" "$rootfs/tmp/hello"
cp -L "$legacy_runtime/bin/bash" "$rootfs/usr/bin/bash"
cp -L "$legacy_runtime/bin/python3" "$rootfs/usr/bin/python3"
cp -a "$legacy_runtime/python3.10" "$rootfs/usr/lib/"
mkdir -p "$rootfs/benchmark/bin/"{metis,psearchy,dedup,swaptions,vm_scale_bench_data}
cp "$benchmark/mosbench/metis_with_radixvm/metis/obj/app/wrmem" "$rootfs/benchmark/bin/metis/"
cp "$benchmark/mosbench/psearchy/mkdb/"{pedsort,pedsort-tc} "$rootfs/benchmark/bin/psearchy/"
cp "$benchmark/mosbench/psearchy/linux_files_index" "$rootfs/benchmark/bin/psearchy/"
cp "$benchmark/dedup-tc" "$rootfs/benchmark/bin/dedup/"
cp "$benchmark/parsec-3.0/pkgs/apps/swaptions/obj/amd64-linux.gcc-tbb/swaptions" "$rootfs/benchmark/bin/swaptions/"
for group in kernels apps; do
    if [[ $group == kernels ]]; then names=(canneal streamcluster dedup)
    else names=(blackscholes bodytrack facesim ferret fluidanimate freqmine vips x264); fi
    for name in "${names[@]}"; do
        mkdir -p "$rootfs/benchmark/bin/$name"
        cp "$benchmark/parsec-3.0/pkgs/$group/$name/inst/amd64-linux.gcc/bin/$name" "$rootfs/benchmark/bin/$name/"
    done
done
perf_binary=${PERF_BIN:-$legacy_runtime/bin/perf}
if [[ ! -x $perf_binary ]]; then
    printf 'Missing matching perf executable: %s\n' "$perf_binary" >&2
    exit 1
fi
cp -L "$perf_binary" "$rootfs/usr/bin/perf"
# Dynamic programs use the original interpreter and recursively resolved libraries.
mapfile -d '' elf_files < <(find "$rootfs/benchmark/bin" "$rootfs/usr/lib/python3.10/lib-dynload" -type f -print0 | \
    xargs -0 -r file -N --mime-type | awk -F ': ' '$2 == "application/x-executable" || $2 == "application/x-pie-executable" || $2 == "application/x-sharedlib" {printf "%s%c", $1, 0}')
python3 "$script_dir/copy-elf-libs.py" --library-dir "$legacy_runtime/lib" \
    --destination "$rootfs/usr/lib/x86_64-linux-gnu" \
    "$rootfs/usr/bin/bash" "$rootfs/usr/bin/python3" "$rootfs/usr/bin/perf" "${elf_files[@]}"
cp -L "$legacy_runtime/lib/ld-linux-x86-64.so.2" "$rootfs/usr/lib64/ld-linux-x86-64.so.2"
cat > "$rootfs/etc/profile" <<'PROFILE'
export PATH=/bin:/sbin:/usr/bin:/usr/sbin:/benchmark/bin
export HOME=/root USER=root LOGNAME=root SHELL=/bin/sh
export PS1='~ # '
mountpoint -q /proc || mount -t proc proc /proc
mountpoint -q /sys || mount -t sysfs sysfs /sys
mountpoint -q /dev || mount -t devtmpfs devtmpfs /dev
mkdir -p /dev/pts /dev/shm
mountpoint -q /dev/pts || mount -t devpts devpts /dev/pts
mountpoint -q /dev/shm || mount -t tmpfs tmpfs /dev/shm
benchmark_device=
if [ -b /dev/vdc ]; then benchmark_device=/dev/vdc
elif [ -b /dev/vda ]; then benchmark_device=/dev/vda; fi
if [ -n "$benchmark_device" ] && ! mountpoint -q /benchmark/bin/vm_scale_bench_data; then
    mount -t ext2 "$benchmark_device" /benchmark/bin/vm_scale_bench_data
fi
cd /root
PROFILE
cat > "$rootfs/init" <<'INIT'
#!/bin/sh
if [ "$#" -eq 0 ]; then set -- /bin/sh -l; fi
exec "$@"
INIT
chmod +x "$rootfs/init"
# The collector is copied only when present; the parent task owns these scripts.
if [[ -d $repo_dir/scripts/breakdown ]]; then
    mkdir -p "$rootfs/opt/breakdown"
    for collector in "$repo_dir"/scripts/breakdown/*.py "$repo_dir"/scripts/breakdown/*.sh "$repo_dir"/scripts/breakdown/*.json; do
        cp -a "$collector" "$rootfs/opt/breakdown/"
    done
    cc -O2 -Wall -Wextra -static "$repo_dir/scripts/breakdown/controls.c" -o "$rootfs/opt/breakdown/controls"
fi
mkdir -p "$rootfs/opt/evaluation"
cp "$repo_dir/scripts/evaluation/collect_rss.py" "$repo_dir/scripts/evaluation/collect_memory.py" "$rootfs/opt/evaluation/"
for diagnostic in mm_smoke clock_probe memory_probe; do
    cc -O2 -Wall -Wextra -static -pthread "$repo_dir/scripts/evaluation/$diagnostic.c" \
        -o "$rootfs/test/$diagnostic"
done
find "$rootfs" -exec touch -h -d "@${SOURCE_DATE_EPOCH:-0}" {} +
(cd "$rootfs" && find . -print0 | LC_ALL=C sort -z | cpio --null --create --format=newc --owner=0:0 --reproducible --quiet | python3 "$script_dir/add-cpio-devices.py" | gzip -n) \
    > "$output_dir/artifact-initramfs.cpio.gz.tmp"
mv "$output_dir/artifact-initramfs.cpio.gz.tmp" "$output_dir/artifact-initramfs.cpio.gz"
printf '%s\n' "$rootfs" > "$output_dir/rootfs.path"
printf 'Archive: %s\nRoot filesystem: %s\n' "$output_dir/artifact-initramfs.cpio.gz" "$rootfs"
