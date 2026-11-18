#!/bin/bash

set -e

# usage: macroparsec.sh [linux|corten-rw|corten-adv] [aster_breakdown]

SCRIPT_DIR=$(dirname "$(readlink -f "$0")")
BENCH_SCRIPT="$SCRIPT_DIR/bench.sh"

SYS_NAME=$1

if [ "$SYS_NAME" != "linux" ] && [ "$SYS_NAME" != "corten-rw" ] && [ "$SYS_NAME" != "corten-adv" ]; then
    echo "Usage: $0 [linux|corten-rw|corten-adv]"
    exit 1
fi



DO_ASTER_BREAKDOWN=$2
if [ "$SYS_NAME" == "linux" ]; then
    DO_ASTER_BREAKDOWN=""
fi

if [ "$SYS_NAME" == "linux" ]; then
    EXTRA_MNT_CMDS="(mountpoint -q /dev || mount -t devtmpfs devtmpfs /dev) && (mountpoint -q /benchmark/bin/vm_scale_bench_data || mount -t ext2 /dev/vda /benchmark/bin/vm_scale_bench_data)"
else
    EXTRA_MNT_CMDS="echo 0"
fi

# The paper excludes ferret and x264. Keep those available only by explicit selection.
read -r -a PARSEC_BENCHES <<< "${CORTEN_PARSEC_BENCHES:-canneal dedup streamcluster blackscholes bodytrack facesim fluidanimate freqmine vips swaptions}"
SEEN_APPS=" "
for BENCH in "${PARSEC_BENCHES[@]}"; do
    case "$BENCH" in
        canneal|dedup|streamcluster|blackscholes|bodytrack|facesim|ferret|fluidanimate|freqmine|vips|x264|swaptions) ;;
        *) echo "Unknown PARSEC application: $BENCH" >&2; exit 2 ;;
    esac
    if [[ "$SEEN_APPS" == *" $BENCH "* ]]; then
        echo "Duplicate PARSEC application: $BENCH" >&2
        exit 2
    fi
    SEEN_APPS+="$BENCH "
done
if [[ ${#PARSEC_BENCHES[@]} == 0 ]]; then
    echo "At least one PARSEC application is required" >&2
    exit 2
fi

BENCH_OUTPUT_FILE="macroparsec_${SYS_NAME}_$(date +%Y%m%d%H%M%S).log"

read -r -a THREAD_COUNTS <<< "${CORTEN_THREAD_COUNTS:-1 8}"
for THREAD_COUNT in "${THREAD_COUNTS[@]}"; do
    export NR_CPUS=$THREAD_COUNT
    for BENCH in "${PARSEC_BENCHES[@]}"; do
        $BENCH_SCRIPT $SYS_NAME $BENCH_OUTPUT_FILE "$EXTRA_MNT_CMDS && /usr/bin/bash /test/corten_benchparsec.sh $BENCH $THREAD_COUNT $DO_ASTER_BREAKDOWN"
    done
done
