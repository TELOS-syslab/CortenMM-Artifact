#!/usr/bin/env bash
# Run inside the reconstructed artifact image with an output directory mounted.
# Saves all recovered sources, binaries, inputs, logs, legacy runtime, and Nix
# closures independently of the original container layers. Never prunes sources.
set -euo pipefail
output=$(realpath -m "${1:?usage: export-payload.sh OUTPUT_DIRECTORY}")
shift
mkdir -p "$output"
archive() {
    local name=$1; shift
    # Buildah follows a hardlink's symlink target when extracting ADD archives.
    # Store each hardlinked entry independently, preserving symlinks themselves.
    tar --hard-dereference --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
        --format=gnu -C / -cf - "$@" | gzip -n > "$output/$name.tar.gz"
}
if [ "$#" -eq 0 ]; then
    set -- workloads linux-corpus linux-baseline runtime
fi
for name in "$@"; do
    case "$name" in
        workloads) archive "$name" root/mm-scalability-benchmark ;;
        linux-corpus) archive "$name" root/linux-2.6.35 ;;
        linux-baseline) archive "$name" root/linux-6.13.8 ;;
        runtime) archive "$name" opt/corten-legacy nix/store ;;
        *) printf 'Unknown archive: %s\n' "$name" >&2; exit 2 ;;
    esac
done
cat > "$output/.containerignore" <<'EOF'
*
!workloads.tar.gz
!linux-corpus.tar.gz
!linux-baseline.tar.gz
!runtime.tar.gz
!SHA256SUMS
EOF
cp "$output/.containerignore" "$output/.dockerignore"
printf 'Preserved payload archives and checksums: %s\n' "$output"
