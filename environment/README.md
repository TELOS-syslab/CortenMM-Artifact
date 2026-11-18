# Recovered CortenMM environment

The image manifests and Linux archive hash are pinned. The Dockerfile combines
the recovered measured workloads with the `corten-7` development tools. It
preserves workload source, build logs, native inputs and original runtime, while
building a static Linux 6.13.8 perf. Source rebuilding of the patched workload
binaries is still incomplete.

Run from the artifact repository root. A rootless Podman installation with KVM
access is sufficient; no host sysctl changes are required. This machine needs
commands outside the editor sandbox to access Podman and KVM.

```sh
export HTTP_PROXY=http://localhost:32451 HTTPS_PROXY=http://localhost:32451
python3 environment/fetch-image.py --source legacy
python3 environment/fetch-image.py --source base
python3 environment/import-image.py legacy
python3 environment/import-image.py base
environment/build.sh
```

Downloads resume from independently checkpointed ranges. Every complete blob is
SHA256 checked before import. Keep `cache/`, `cache-base/`, and `cache-linux/` to
avoid downloading them again. Image imports briefly hold Podman's storage lock;
other Podman operations can wait during a large layer unpack.

## Independent payload export

The tested recovery export is recorded in `payload-export.lock.json`. Its
network-disabled payload-image build and full native/runtime content checks pass;
`build-result.json` records the image identity and validation evidence.

The export preserves every file from the recovered benchmark tree, including
sources, binaries, native inputs and historical build logs. It avoids depending
on the entire legacy container when rebuilding the environment later. Its
archives contain the original binaries; they are not source-build results.

```sh
mkdir -p environment/output/payload
podman run --rm -v "$PWD":/artifact localhost/cortenmm-artifact:corten-7 \
  bash /artifact/environment/export-payload.sh /artifact/environment/output/payload
podman build --layers --pull=never --network=none -f environment/Dockerfile.payload \
  -t localhost/cortenmm-legacy-payload:locked environment/output/payload
CORTEN_PAYLOAD_IMAGE=localhost/cortenmm-legacy-payload:locked environment/build.sh
```

A reconstructed payload
image is scratch-based and is used only as a file source. The pinned development
base and its package/Rust dependencies still need their own caches for a fully
offline build. The exporter stores hardlinked entries independently because
Buildah's archive extraction can follow a hardlink to a relative symlink in the
Nix store and fail. Symlink text, file bytes and permissions are preserved.
The separate archive layers allow a failed import to resume from completed layers.
To regenerate one archive while keeping the other verified exports, append its
name to the exporter command, for example `OUTPUT_DIRECTORY runtime`. Retain all four archives for a complete recovery.

Verify the imported native payload against its expected layout and
the runtime against its export (no tools are required inside the scratch image):

```sh
podman unshare bash -eu -c '
  payload_root=$(podman image mount localhost/cortenmm-legacy-payload:locked)
  trap "podman image unmount localhost/cortenmm-legacy-payload:locked >/dev/null" EXIT
  python3 environment/verify-payload-root.py --root "$payload_root" \
    --runtime-archive environment/output/payload/runtime.tar.gz \
    --output environment/output/payload-verification.json
'
```

The development package set is locked in `ubuntu-packages.lock`: all 147 exact
versions came from the successful initial resolution of snapshot
`20261012T000000Z`. Ordinary signed Ubuntu archive metadata serves those same
versions during the snapshot-service outage; unavailable versions cause a hard
failure. The image retains a package version inventory and SHA256s of downloaded
.deb files. Set Docker build argument `UBUNTU_MIRROR` to the snapshot URL when
using its retained historical package set.


Keep measurements and useful configuration without generating provenance hashes
or checksum ledgers. Payload/runtime byte comparisons and upstream image/download
integrity checks remain functional checks.
