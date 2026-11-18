#!/usr/bin/env bash
# Run inside the recovered environment. Never overwrites an existing disk.
set -euo pipefail
output=$(realpath -m "${1:?usage: build-data-image.sh NEW_OUTPUT_IMAGE}")
if [[ -e $output ]]; then
    printf 'Refusing to overwrite existing benchmark disk: %s\n' "$output" >&2
    exit 1
fi
benchmark=/root/mm-scalability-benchmark
mkdir -p "$(dirname "$output")"
staging=$(mktemp -d "${output}.data.XXXXXX")
cp -a "$benchmark/data/." "$staging/"
cp -a /root/linux-2.6.35 "$staging/"
for group in kernels apps; do
    if [[ $group == kernels ]]; then names=(canneal streamcluster dedup)
    else names=(blackscholes bodytrack facesim ferret fluidanimate freqmine vips x264); fi
    for name in "${names[@]}"; do
        mkdir -p "$staging/$name"
        if [[ $name != streamcluster ]]; then
            tar -xf "$benchmark/parsec-3.0/pkgs/$group/$name/inputs/input_native.tar" -C "$staging/$name"
        fi
    done
done
image_tmp=$(mktemp "${output}.tmp.XXXXXX")
truncate -s 8G "$image_tmp"
mke2fs -q -t ext2 -F -b 4096 -m 0 -d "$staging" "$image_tmp"
e2fsck -fn "$image_tmp"
mv "$image_tmp" "$output"
printf 'Disk: %s\nRetained input staging: %s\n' "$output" "$staging"
