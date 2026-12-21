#!/bin/bash
# Run in a new experiment directory with the staged app/ payload.
set -euo pipefail
here=$(dirname "$(realpath "$0")")
for item in app.img db.img fill.log app/guest.py app/cpu_profile.py; do
    test ! -e "$item" || { echo "Existing input: $item" >&2; exit 1; }
done
scratch=$(mktemp -d "${TMPDIR:-/dev/shm}/file-macro.XXXXXXXX")
echo "Database staging directory: $scratch"
cp "$here/guest.py" "$here/cpu_profile.py" app/
app/lib/ld-linux-x86-64.so.2 --library-path app/lib app/db_bench \
    --db="$scratch/db" --num=2000000 --value_size=4096 --benchmarks=fillrandom >fill.log 2>&1
grep -E '^workers_done=2000000 wall_us=[1-9][0-9]*$' fill.log
/usr/sbin/mke2fs -t ext2 -q -F -b 4096 -d "$scratch" db.img 8G
/usr/sbin/mke2fs -t ext2 -q -F -b 4096 -d app app.img 64M
