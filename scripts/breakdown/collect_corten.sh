#!/bin/sh
# Run in a profiling Corten guest. Entire child process tree is the declared region.
# Keep this shell alive: it owns scope and is the parent of the workload.
set -u
if [ "$#" -lt 2 ]; then
    echo 'usage: collect_corten.sh OUTPUT -- COMMAND [ARG ...]' >&2
    exit 2
fi
output=$1
shift
[ "${1-}" != -- ] || shift
[ "$#" -gt 0 ] || exit 2
[ ! -e "$output" ] || { echo 'output already exists' >&2; exit 2; }
mkdir -p "$output" || exit 2
endpoint=/proc/breakdown-counters
[ -w "$endpoint" ] || { echo 'breakdown feature/privilege unavailable' > "$output/error.txt"; exit 2; }
printf '%s\0' "$@" > "$output/command.argv0"
printf '%s\n' 'whole child command with shell start/wait/stop overhead; no internal benchmark markers' > "$output/window-definition.txt"
echo "${CORTEN_BREAKDOWN_MODE:-${CORTEN_BREAKDOWN_EVENTS_PER_CPU:-2}}" > "$endpoint" || exit 2
trap 'echo 0 > "$endpoint"; cat "$endpoint" > "$output/events.raw.jsonl"' EXIT
"$@" > "$output/workload.stdout" 2> "$output/workload.stderr"
status=$?
echo 0 > "$endpoint" || exit 2
trap - EXIT
echo "$status" > "$output/exit_status"
cat "$endpoint" > "$output/events.raw.jsonl" || exit 2
# Serial transport survives disposable guest disks; retain the raw text unchanged.
# BusyBox tar/base64 are sufficient; all raw outputs are preserved together.
[ "${CORTEN_BREAKDOWN_SERIAL_EXPORT:-0}" = 1 ] || exit "$status"
archive="$output.tar.gz"
tar -czf "$archive" -C "$output" . || exit 2
echo '__BREAKDOWN_ARCHIVE_BEGIN__'
base64 "$archive"
echo '__BREAKDOWN_ARCHIVE_END__'
exit "$status"
