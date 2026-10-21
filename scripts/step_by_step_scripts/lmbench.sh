#!/usr/bin/env bash
set -euo pipefail
system=${1:?Usage: lmbench.sh SYSTEM}
case "$system" in linux|corten-rw|corten-adv) ;; *) exit 2 ;; esac
script_dir=$(cd "$(dirname "$0")" && pwd)
output="lmbench_${system}_$(date +%Y%m%d%H%M%S).log"
export NR_CPUS=1
for mode in fork exec shell; do
    bash "$script_dir/bench.sh" "$system" "$output" \
        "cp /benchmark/bin/lmbench/hello /tmp/hello && cd /tmp && /benchmark/bin/lmbench/lat_proc -P 1 $mode"
done
