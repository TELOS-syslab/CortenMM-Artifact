#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_DIR=$(realpath "$SCRIPT_DIR/..")
RUNTIME=${CORTEN_RUNTIME:-podman}
export CORTEN_IMAGE=${CORTEN_IMAGE:-localhost/cortenmm-artifact:corten-7}
OUTPUT=${CORTEN_RESULTS_DIR:-$REPO_DIR/experiment_outputs/evaluation-$(date +%Y%m%dT%H%M%S)}
mkdir -p "$OUTPUT"
OUTPUT=$(realpath "$OUTPUT")
python3 "$SCRIPT_DIR/evaluation/preflight.py" --runtime "$RUNTIME" \
    --image "$CORTEN_IMAGE" --output "$OUTPUT/preflight.json"
ARGS=(run --rm --network=host --device=/dev/kvm
      -v "$REPO_DIR:$REPO_DIR" -w "$REPO_DIR")
# Preserve supplementary KVM access for rootless Podman.
case "$RUNTIME" in
    podman) ARGS+=(--group-add keep-groups) ;;
    docker) ARGS+=(--group-add "$(stat -c %g /dev/kvm)") ;;
    *) echo "CORTEN_RUNTIME must be podman or docker" >&2; exit 2 ;;
esac
case "$OUTPUT/" in
    "$REPO_DIR/"*) ;;
    *) ARGS+=(-v "$OUTPUT:$OUTPUT") ;;
esac
for KEY in CORTEN_IMAGE CORTEN_RUN_ARGS CORTEN_PREBUILT_MANIFEST CORTEN_BOOT_TIMEOUT CORTEN_WORKLOAD_TIMEOUT \
           ARTIFACT_INITRAMFS ARTIFACT_EXT2_IMAGE ARTIFACT_EXFAT_IMAGE BENCH_DATA_IMAGE BENCH_MEM_GB LINUX_KERNEL LINUX_CMDLINE \
           QEMU QMP_PORT HTTP_PROXY HTTPS_PROXY http_proxy https_proxy; do
    if [[ -v $KEY ]]; then ARGS+=(-e "$KEY=${!KEY}"); fi
done
exec "$RUNTIME" "${ARGS[@]}" "$CORTEN_IMAGE" \
    bash "$SCRIPT_DIR/container_run_all_experiments.sh" --output "$OUTPUT" "$@"
