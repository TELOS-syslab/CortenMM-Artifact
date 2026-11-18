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
