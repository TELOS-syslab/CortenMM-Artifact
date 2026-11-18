#!/usr/bin/env bash
# Run inside the original image; read application/tool metadata, never shell history.
set -euo pipefail
cat /etc/os-release
printf '\nRoot application directories:\n'
find /root -mindepth 1 -maxdepth 1 -type d -print
printf '\nLegacy application sizes:\n'
du -sh /root/mm-scalability-benchmark /root/linux-2.6.35 /root/linux-6.13.8 /nix/store
printf '\nRecorded compiler locations:\n'
for candidate in /root/gcc-4.8.5/install/bin/gcc /root/tz_utils/gcc-4.8.5/install/bin/gcc /usr/bin/gcc; do
    if [[ -x $candidate ]]; then "$candidate" --version | head -n1; else printf 'Absent: %s\n' "$candidate"; fi
done
printf '\nDevelopment tools:\n'
/usr/local/qemu/bin/qemu-system-x86_64 --version
nix --version
python3 --version
dpkg-query -W gcc g++ libtcmalloc-minimal4 libc6 libdb5.3 python3-minimal
printf '\nWorkload runtime dependencies:\n'
for binary in \
    /root/mm-scalability-benchmark/mosbench/metis_with_radixvm/metis/obj/app/wrmem \
    /root/mm-scalability-benchmark/mosbench/psearchy/mkdb/pedsort \
    /root/mm-scalability-benchmark/mosbench/psearchy/mkdb/pedsort-tc \
    /root/mm-scalability-benchmark/dedup-tc \
    /root/mm-scalability-benchmark/parsec-3.0/pkgs/apps/swaptions/obj/amd64-linux.gcc-tbb/swaptions; do
    file "$binary"
    readelf -p .comment "$binary"
    ldd "$binary" || true
done
