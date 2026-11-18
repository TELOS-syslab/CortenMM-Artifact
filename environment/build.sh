#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
"$script_dir/fetch-linux.sh"
# --network=host lets the optional localhost HTTP proxy work during build.
# Proxy settings are build arguments only, not permanent image environment.
args=(--format=docker --network=host --layers --pull=never --skip-unused-stages=false -t localhost/cortenmm-artifact:corten-7)
for key in HTTP_PROXY HTTPS_PROXY http_proxy https_proxy; do
    if [[ -n ${!key:-} ]]; then args+=(--build-arg "$key=${!key}"); fi
done
# apt honors lowercase proxy variables; normalize uppercase-only callers.
if [[ -n ${HTTP_PROXY:-} && -z ${http_proxy:-} ]]; then args+=(--build-arg "http_proxy=$HTTP_PROXY"); fi
if [[ -n ${HTTPS_PROXY:-} && -z ${https_proxy:-} ]]; then args+=(--build-arg "https_proxy=$HTTPS_PROXY"); fi
if [[ -n ${CORTEN_UBUNTU_MIRROR:-} ]]; then args+=(--build-arg "UBUNTU_MIRROR=$CORTEN_UBUNTU_MIRROR"); fi
if [[ -n ${CORTEN_PAYLOAD_IMAGE:-} ]]; then
    args+=(--skip-unused-stages=true --build-arg "PAYLOAD_IMAGE=$CORTEN_PAYLOAD_IMAGE")
fi
podman build "${args[@]}" "$script_dir"
