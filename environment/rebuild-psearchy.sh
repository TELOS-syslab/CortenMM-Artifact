#!/usr/bin/env bash
# Recover a source-build route without overwriting measured original binaries.
# Run in the locked legacy image: its installed compiler is Ubuntu GCC 11.4.0.
set -euo pipefail
output=$(realpath -m "${1:?usage: rebuild-psearchy.sh OUTPUT_DIRECTORY}")
source=/root/mm-scalability-benchmark/mosbench/psearchy/mkdb
[[ $(g++ -dumpfullversion) == 11.4.0 ]] || {
    printf 'This recipe requires recovered Ubuntu GCC 11.4.0.\n' >&2; exit 1;
}
mkdir -p "$output"
mkdir -p "$output/source"
cp -a "$source/." "$output/source/"
header_deb="$output/libdb5.3-dev.deb"
if [[ ! -f $header_deb ]]; then
    curl -fL --retry 4 https://snapshot.ubuntu.com/ubuntu/20250812T000000Z/pool/main/d/db5.3/libdb5.3-dev_5.3.28+dfsg1-0.8ubuntu3_amd64.deb -o "$header_deb"
fi
printf '9eb734b0b44288e489937e91382f8bd094f5e488ff6969875698a208ac5f31d7  %s\n' "$header_deb" | sha256sum -c -
dpkg-deb -x "$header_deb" "$output/sysroot"
# The development package points libdb.so at the separately installed runtime.
ln -sfn /lib/x86_64-linux-gnu/libdb-5.3.so "$output/sysroot/usr/lib/x86_64-linux-gnu/libdb-5.3.so"
cd "$output/source"
# Preserve the original generated primes.C, source files, and historical logs.
rm -f -- *.o *.d pedsort pedsort-tc
make -j4 CXX=g++ CPPFLAGS="-I$output/sysroot/usr/include" LDFLAGS="-L$output/sysroot/usr/lib/x86_64-linux-gnu"
g++ -o pedsort-tc args.o pedsort.o primes.o -L"$output/sysroot/usr/lib/x86_64-linux-gnu" -ldb -lpthread /lib/x86_64-linux-gnu/libtcmalloc_minimal.so.4
cmp "$source/pedsort" pedsort
cmp "$source/pedsort-tc" pedsort-tc
g++ --version > "$output/compiler.txt"
for program in pedsort pedsort-tc; do
    readelf -d "$program" > "$output/$program.dynamic.txt"
    grep -q 'Shared library: \[libdb-5.3.so\]' "$output/$program.dynamic.txt"
    readelf -p .comment "$program" > "$output/$program.compiler.txt"
done
grep -q 'Shared library: \[libtcmalloc_minimal.so.4\]' "$output/pedsort-tc.dynamic.txt"
printf 'Rebuilt byte-identical Psearchy variants in %s/source.\n' "$output"
