#!/bin/bash
# Package the same binaries and shared libraries for both guest systems.
set -euo pipefail
prefix=$1
out=$2
mkdir -p "$out"/{lib,htdocs}
export LD_LIBRARY_PATH="$prefix/usr/lib/x86_64-linux-gnu"
cp "$prefix"/{usr/sbin/apache2,wrk-4.1.0/wrk,usr/lib/apache2/modules/mod_{authz_core,mpm_worker}.so,leveldb-1.23/db_bench} "$out/"
ldd "$out"/{apache2,wrk,mod*.so,db_bench} | awk '/=> \// {print $3}' | sort -u | xargs -I{} cp -L {} "$out/lib/"
cp -L /lib64/ld-linux-x86-64.so.2 "$out/lib/"
dd if=/dev/zero of="$out/htdocs/blob" bs=65536 count=1
gcc -O2 -shared -fPIC -o "$out/mapping.so" "$(dirname "$0")"/mapping.c

# Keep the original TCP experiment as the default.
case ${HTTP_TRANSPORT:-tcp} in
    tcp) test ! -e "$out/local.so" || { echo "Use a clean TCP payload directory" >&2; exit 1; } ;;
    unix) gcc -O3 -shared -fPIC -o "$out/local.so" "$(dirname "$0")"/local.c ;;
    *) echo "HTTP_TRANSPORT must be tcp or unix" >&2; exit 1 ;;
esac
