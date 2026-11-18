#!/usr/bin/env bash
# Run a recovered ELF executable with its original Ubuntu 22.04 runtime.
set -euo pipefail
runtime=${CORTEN_LEGACY_RUNTIME:-/opt/corten-legacy}
if [[ $# -eq 0 ]]; then
    printf 'Usage: legacy-exec.sh ELF_EXECUTABLE [ARGUMENT ...]\n' >&2
    exit 2
fi
exec "$runtime/lib/ld-linux-x86-64.so.2" --library-path "$runtime/lib" "$@"
