#!/usr/bin/env bash
# Container dependency checks. Does not run formal verification or benchmarks.
set -euo pipefail
command -v nix-build
rustup run nightly-2026-07-21 rustc --version
/usr/local/qemu/bin/qemu-system-x86_64 --version
for tool in tmux mke2fs debugfs cpio gcc g++ latex dvipng; do command -v "$tool"; done
python3 -c 'import matplotlib, numpy, pexpect; print("matplotlib", matplotlib.__version__)'
kpsewhich libertine.sty
root=/root/mm-scalability-benchmark
for file in \
    mosbench/metis_with_radixvm/metis/obj/app/wrmem \
    mosbench/psearchy/mkdb/pedsort \
    mosbench/psearchy/mkdb/pedsort-tc \
    mosbench/psearchy/linux_files_index \
    dedup-tc; do test -s "$root/$file"; done
for kernel in canneal streamcluster dedup; do
    test -x "$root/parsec-3.0/pkgs/kernels/$kernel/inst/amd64-linux.gcc/bin/$kernel"
    if [[ $kernel != streamcluster ]]; then
        test -s "$root/parsec-3.0/pkgs/kernels/$kernel/inputs/input_native.tar"
    fi
done
for app in blackscholes bodytrack facesim ferret fluidanimate freqmine vips x264; do
    test -x "$root/parsec-3.0/pkgs/apps/$app/inst/amd64-linux.gcc/bin/$app"
    test -s "$root/parsec-3.0/pkgs/apps/$app/inputs/input_native.tar"
done
test -x "$root/parsec-3.0/pkgs/apps/swaptions/obj/amd64-linux.gcc-tbb/swaptions"
test -s /root/linux-6.13.8/bzImage
test -d /root/linux-2.6.35/kernel
test -d "$root/data"
for library in ld-linux-x86-64.so.2 libstdc++.so.6 libgcc_s.so.1 libc.so.6 libm.so.6 libdb-5.3.so libgomp.so.1.0.0 libtcmalloc_minimal.so.4 libtinfo.so.6.3; do
    test -s "/opt/corten-legacy/lib/$library"
done
/opt/corten-legacy/lib/ld-linux-x86-64.so.2 --library-path /opt/corten-legacy/lib /opt/corten-legacy/bin/bash --version
/opt/corten-legacy/bin/perf version
printf 'Environment dependency checks passed.\n'
