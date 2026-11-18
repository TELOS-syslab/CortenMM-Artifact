#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 2 ]]; then
    echo "Usage: $0 MATRIX_JSON OUTPUT_DIRECTORY" >&2
    exit 2
fi
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
REPO_DIR=$(realpath "$SCRIPT_DIR/..")
MATRIX=$(realpath "$1")
mkdir -p "$2"
OUTPUT=$(realpath "$2")
ARGS=(run --rm -v "$REPO_DIR:$REPO_DIR" -w "$REPO_DIR" -e MPLCONFIGDIR=/tmp/matplotlib)
case "$MATRIX/" in "$REPO_DIR/"*) ;; *) ARGS+=(-v "$(dirname "$MATRIX"):$(dirname "$MATRIX")") ;; esac
case "$OUTPUT/" in "$REPO_DIR/"*) ;; *) ARGS+=(-v "$OUTPUT:$OUTPUT") ;; esac
ARGS+=(-e "CORTEN_REPORT_PURPOSE=${CORTEN_REPORT_PURPOSE:-diagnostic}")
exec "${CORTEN_RUNTIME:-podman}" "${ARGS[@]}" "${CORTEN_IMAGE:-localhost/cortenmm-artifact:corten-7}" \
    bash "$SCRIPT_DIR/container_plot_all_experiments.sh" "$MATRIX" "$OUTPUT"
