#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 2 ]]; then
    echo "Usage: $0 MATRIX_JSON OUTPUT_DIRECTORY" >&2
    exit 2
fi
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
STATUS=0
python3 "$SCRIPT_DIR/evaluation/summarize_matrix.py" "$1" --output "$2/summaries" \
    --purpose "${CORTEN_REPORT_PURPOSE:-diagnostic}" || STATUS=$?
if [[ -f "$2/summaries/index.json" ]]; then
    mapfile -d '' -t REPORTS < <(python3 - "$2/summaries/index.json" <<'PY'
import json,sys
for report in json.load(open(sys.argv[1]))['summaries']:
    sys.stdout.buffer.write(report['report'].encode()+b'\0')
PY
)
    if (( ${#REPORTS[@]} )); then
        python3 "$SCRIPT_DIR/evaluation/plot_summary.py" --output "$2/plots" "${REPORTS[@]}"
    fi
fi
exit "$STATUS"
