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
podman run --rm --network=host --device=/dev/kvm --group-add keep-groups \
  -v "$PWD":/artifact localhost/cortenmm-artifact:corten-7 \
  bash /artifact/environment/build-initramfs.sh /artifact/cortenmm-adv
```

Downloads resume from independently checkpointed ranges. Every complete blob is
SHA256 checked before import. Keep `cache/`, `cache-base/`, and `cache-linux/` to
avoid downloading them again. Image imports briefly hold Podman's storage lock;
other Podman operations can wait during a large layer unpack.

The guest archive is `cortenmm-adv/test/initramfs/build/artifact-initramfs.cpio.gz`.
Both kernels use it; the original benchmark disk at
`cortenmm-adv/test/build/bench_data.img` is retained. `ARTIFACT_INITRAMFS` and
`BENCH_DATA_IMAGE` override those paths in the evaluation wrappers.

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

## Psearchy source rebuild

The recovered compiler and runtime can rebuild both patched Psearchy variants
without replacing the measured binaries. The script verifies the missing
Berkeley DB headers against a fixed archive hash and requires GCC 11.4.0.

```sh
podman run --rm --network=host -e HTTPS_PROXY -e HTTP_PROXY \
  -v "$PWD":/artifact ghcr.io/telos-syslab/cortenmm-artifact-env:v4.1 \
  bash /artifact/environment/rebuild-psearchy.sh /artifact/environment/output/psearchy-rebuild
```

`check-psearchy.py` runs original and rebuilt variants over the same bounded
corpus; `psearchy-dump.c` and `compare-psearchy.py` compare logical database
records as well as postings. The recovered GCC 4.8.5 toolchain builds RadixVM. See
`../scripts/evaluation/baselines/recover_gcc48.py`. Metis/PARSEC source rebuilds
still require recovering their package-specific build settings. The accepted
environment preserves and verifies the original measured binaries.

The development package set is locked in `ubuntu-packages.lock`: all 147 exact
versions came from the successful initial resolution of snapshot
`20261012T000000Z`. Ordinary signed Ubuntu archive metadata serves those same
versions during the snapshot-service outage; unavailable versions cause a hard
failure. The image retains a package version inventory and SHA256s of downloaded
.deb files. Set Docker build argument `UBUNTU_MIRROR` to the snapshot URL when
using its retained historical package set.

The guest archive installs the original dynamic loader and workload libraries.
For a direct container-side run of a recovered ELF binary, use
`environment/legacy-exec.sh /root/mm-scalability-benchmark/... [arguments]` to
select that original runtime explicitly. Invoking it normally in Ubuntu 24.04
would otherwise select the newer container runtime; those runs should not be
mixed with guest measurements.

If the preserved benchmark disk is unavailable, build a new one without loop
mounts or elevated container privileges. The helper requires a new output path
and refuses to overwrite an existing disk:

```sh
podman run --rm -v "$PWD":/artifact localhost/cortenmm-artifact:corten-7 \
  bash /artifact/environment/build-data-image.sh /artifact/environment/output/bench_data.img
```

Set `BENCH_DATA_IMAGE` to that output. Inputs follow the original artifact's
native PARSEC selection and Linux corpus recipe; swaptions and streamcluster
generate their own inputs. Filesystem metadata can vary between builds, so the
helper records the resulting disk hash rather than promising identical image
bytes. The original cached disk remains the default during this migration.

After creating the archive, its retained staging can be checked in the same
container with:

```sh
bash /artifact/environment/validate-initramfs.sh /artifact/cortenmm-adv/test/initramfs/build
python3 /artifact/environment/validate-package-lock.py /opt/corten-environment/ubuntu-packages.lock
```

These check archive integrity, basic guest runtime imports, static diagnostic
binaries and installed package versions. A guest boot and actual perf sampling
are separate acceptance checks; see the recorded migration evidence.

## Locked project dependencies before offline builds

The development image provides compilers and development tools; a selected
project revision can require additional Cargo package versions. Prepare its
root and `osdk/Cargo.lock` dependencies before starting offline acceptance. Use
a fresh private extraction of the selected source and a new evidence directory:

```sh
podman exec corten-env-final python3 /artifact/environment/prepare-project-deps.py \
  --source /artifact/PATH-TO-PRIVATE-SELECTED-SOURCE \
  --output /artifact/PATH-TO-NEW-DEPENDENCY-EVIDENCE \
  --proxy http://localhost:32451
```

The helper pins installed `nightly-2026-07-21`, disables toolchain installation,
records lockfile hashes, fetches with `--locked`, and checks both `fetch` and
`metadata` with `--locked --offline`. It also prepares the pinned toolchain's
build-std dependencies using a private copy of its rust-library workspace.
Command logs and a result receipt stay in the evidence directory. It does not
compile the SDK or kernel. Continue to acceptance only after the receipt passes
and source/lock identities remain unchanged. Builds then use
`CARGO_NET_OFFLINE=true` and `RUSTUP_AUTO_INSTALL=0`; a missing dependency remains
a failed build, not permission to update a lock or install a toolchain.

This preparation populates the running container's `/root/.cargo`; it does not
change or replace the pinned image. Recreating the container requires preparing
the cache again, or restoring a separately verified cache.

Keep measurements and useful configuration without generating provenance hashes
or checksum ledgers. Payload/runtime byte comparisons and upstream image/download
integrity checks remain functional checks.
