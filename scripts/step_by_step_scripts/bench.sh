#!/usr/bin/env bash
# One bounded, noninteractive VM trial. Raw output and provenance are retained.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo "Usage: $0 {linux|corten-rw|corten-adv} OUTPUT_LOG GUEST_COMMAND" >&2
    exit 2
fi
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_DIR=$(realpath "$SCRIPT_DIR/../..")
TEST_RESULTS_DIR=${CORTEN_RESULTS_DIR:-$REPO_DIR/experiment_outputs}
NR_CPUS=${NR_CPUS:-$(nproc)}
if [[ ! "$NR_CPUS" =~ ^[1-9][0-9]*$ ]]; then
    echo "NR_CPUS must be positive" >&2
    exit 2
fi
MEM_SIZE=${BENCH_MEM_GB:-$((NR_CPUS * 2))}
if [[ -z ${BENCH_MEM_GB:-} && $MEM_SIZE -lt 64 ]]; then MEM_SIZE=64; fi
export QMP_PORT=${QMP_PORT:-13336}
export ARTIFACT_INITRAMFS=${ARTIFACT_INITRAMFS:-$REPO_DIR/cortenmm-adv/test/initramfs/build/artifact-initramfs.cpio.gz}
BENCH_TARGET=$1
BENCH_OUTPUT_FILE_NAME=$2
COMMAND_IN_VM=$3
ARTIFACT_ARGS=(--artifact "$ARTIFACT_INITRAMFS")
mkdir -p "$TEST_RESULTS_DIR"
RUN_DIR=${BENCH_RUN_DIR:-$TEST_RESULTS_DIR/runs/${BENCH_OUTPUT_FILE_NAME%.log}/$(date +%Y%m%dT%H%M%S%N)}
mkdir -p "$RUN_DIR"
case "$BENCH_TARGET" in
    linux)
        WORK_DIR=$REPO_DIR
        LAUNCH=(bash "$SCRIPT_DIR/start_linux.sh" "$NR_CPUS" "$MEM_SIZE")
        SHUTDOWN='poweroff -f'
        ARTIFACT_ARGS+=(--artifact "${LINUX_KERNEL:-/root/linux-6.13.8/bzImage}")
        ;;
    corten-rw|corten-adv)
        if [[ -n ${CORTEN_PREBUILT_MANIFEST:-} ]]; then
            if [[ -n ${CORTEN_RUN_ARGS:-} || -n ${BENCH_RESULTS_IMAGE:-} ]]; then
                echo "Prebuilt ordinary kernels cannot apply make feature overrides or result-disk overrides" >&2
                exit 2
            fi
            PREBUILT_TOOL="$REPO_DIR/scripts/evaluation/prebuilt_corten.py"
            python3 "$PREBUILT_TOOL" describe --manifest "$CORTEN_PREBUILT_MANIFEST" \
                --system "$BENCH_TARGET" --output "$RUN_DIR/prebuilt-source.json"
            WORK_DIR=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["variant"]["source_root"])' "$RUN_DIR/prebuilt-source.json")
            LAUNCH=(python3 "$PREBUILT_TOOL" launch --manifest "$CORTEN_PREBUILT_MANIFEST"
                    --system "$BENCH_TARGET" --cpus "$NR_CPUS" --memory-gib "$MEM_SIZE"
                    --qmp-port "$QMP_PORT" --output "$RUN_DIR/prebuilt-launch.json")
            mapfile -d '' -t PREBUILT_ARTIFACTS < <(python3 - "$RUN_DIR/prebuilt-source.json" <<'PY_PATHS'
import json,sys
record=json.load(open(sys.argv[1]))
for item in [record['manifest'], *record['variant']['artifacts'], record['variant']['receipt'],
             *record['variant']['build_evidence'], *record['runtime_inputs'].values()]:
    sys.stdout.buffer.write(item['path'].encode()+b'\0')
PY_PATHS
            )
            ARTIFACT_ARGS+=(--artifact "$RUN_DIR/prebuilt-source.json")
            for PREBUILT_PATH in "${PREBUILT_ARTIFACTS[@]}"; do
                ARTIFACT_ARGS+=(--artifact "$PREBUILT_PATH")
            done
        else
            WORK_DIR="$REPO_DIR/cortenmm-${BENCH_TARGET#corten-}"
            LAUNCH=(make run_benchmark "SMP=$NR_CPUS" "MEM=${MEM_SIZE}G" RELEASE_LTO=1)
            # Parse optional make arguments as argv, never execute them as shell code.
            mapfile -d '' -t EXTRA_ARGS < <(python3 -c 'import os,shlex,sys; sys.stdout.buffer.write(b"".join(x.encode()+b"\0" for x in shlex.split(os.environ.get("CORTEN_RUN_ARGS", ""))))')
            LAUNCH+=("${EXTRA_ARGS[@]}")
            ARTIFACT_ARGS+=(--artifact "$WORK_DIR/target/osdk/asterinas-osdk-bin.elf"
                           --artifact "$WORK_DIR/target/osdk/asterinas-osdk-bin.iso"
                           --artifact "$WORK_DIR/target/osdk/asterinas-run-base/Cargo.lock")
        fi
        SHUTDOWN='poweroff -f'
        ;;
    *) echo "Unknown benchmark target: $BENCH_TARGET" >&2; exit 2 ;;
esac
python3 - "$RUN_DIR/config.json" "$BENCH_TARGET" "$NR_CPUS" "$MEM_SIZE" <<'PY'
import json, os, sys
with open(sys.argv[1], 'x') as output:
    json.dump({'system':os.environ.get('CORTEN_SYSTEM_LABEL',sys.argv[2]), 'kernel_target':sys.argv[2], 'cpus':int(sys.argv[3]), 'memory_gib':int(sys.argv[4]),
               'environment':{k:os.environ[k] for k in ['CORTEN_RUN_ARGS','ARTIFACT_INITRAMFS','ARTIFACT_EXT2_IMAGE','ARTIFACT_EXFAT_IMAGE','BENCH_DATA_IMAGE','BENCH_RESULTS_IMAGE','LINUX_KERNEL','LINUX_CMDLINE','QEMU','QMP_PORT','CORTEN_IMAGE','CORTEN_PREBUILT_MANIFEST'] if k in os.environ}}, output, indent=2)
    output.write('\n')
PY
STATUS=0
python3 "$REPO_DIR/scripts/evaluation/run_vm.py" \
    --cwd "$WORK_DIR" --output "$RUN_DIR" --command "$COMMAND_IN_VM" \
    --boot-timeout "${CORTEN_BOOT_TIMEOUT:-1800}" --timeout "${CORTEN_WORKLOAD_TIMEOUT:-7200}" \
    --qmp-port "$QMP_PORT" --cpus "$NR_CPUS" --shutdown "$SHUTDOWN" \
    "${ARTIFACT_ARGS[@]}" \
    -- "${LAUNCH[@]}" || STATUS=$?
if [[ -f "$RUN_DIR/serial.log" ]]; then
    cat "$RUN_DIR/serial.log" >> "$TEST_RESULTS_DIR/$BENCH_OUTPUT_FILE_NAME"
fi
echo "Trial manifest: $RUN_DIR/result.json"
exit "$STATUS"
