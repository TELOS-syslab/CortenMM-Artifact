#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
# Run inside the same PID namespace as QEMU so QMP CPU IDs can be pinned.
exec python3 "$SCRIPT_DIR/evaluation/run_matrix.py" "$@"
