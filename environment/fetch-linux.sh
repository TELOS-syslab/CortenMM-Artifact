#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cache_dir="$script_dir/cache-linux"
archive="$cache_dir/linux-6.13.8.tar.xz"
expected=259afa59d73d676bec2ae89beacd949e08d54d3f70a7f8b0a742315095751abb
mkdir -p "$cache_dir"
if [[ -f $archive ]] && printf '%s  %s\n' "$expected" "$archive" | sha256sum --check --status; then
    exit 0
fi
for attempt in 1 2 3 4 5; do
    if curl --fail --location --continue-at - --connect-timeout 30 \
        https://cdn.kernel.org/pub/linux/kernel/v6.x/linux-6.13.8.tar.xz --output "$archive"; then
        break
    fi
done
printf '%s  %s\n' "$expected" "$archive" | sha256sum --check
