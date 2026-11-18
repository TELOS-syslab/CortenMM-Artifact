# Recompose the original benchmark payload on the corten-7 development image.
# Build context: environment/ (not the artifact repository).
# Both image references select immutable Linux/amd64 manifests.
ARG DEV_IMAGE=docker.io/asterinas/kernel-dev@sha256:b2cc0b29cbd7355fc4587f3d2a2a44cac6f7e69839f023cf0f49ce2a4f1f65ed
ARG LEGACY_IMAGE=ghcr.io/telos-syslab/cortenmm-artifact-env@sha256:093673dd262a290730f8e191d3c92c33f9f6a8c8bdb136e80ee77be2fb3d1c58
ARG PAYLOAD_IMAGE=legacy
FROM ${DEV_IMAGE} AS development
SHELL ["/bin/bash", "-euo", "pipefail", "-c"]
ARG DEBIAN_FRONTEND=noninteractive
# Exact versions were resolved against Ubuntu snapshot 20261012T000000Z.
# Signed archive metadata can serve identical package versions during snapshot
# outages; no newer-version substitution is permitted.
ARG UBUNTU_MIRROR=https://archive.ubuntu.com/ubuntu
COPY ubuntu-packages.lock /opt/corten-environment/ubuntu-packages.lock
RUN --mount=type=cache,target=/var/cache/apt \
    rm -f /etc/apt/sources.list /etc/apt/sources.list.d/*.sources /etc/apt/sources.list.d/*.list && \
    printf '%s\n' \
      "deb [check-valid-until=no] ${UBUNTU_MIRROR} noble main restricted universe multiverse" \
      "deb [check-valid-until=no] ${UBUNTU_MIRROR} noble-updates main restricted universe multiverse" \
      "deb [check-valid-until=no] ${UBUNTU_MIRROR} noble-security main restricted universe multiverse" \
      > /etc/apt/sources.list && \
    rm -f /etc/apt/apt.conf.d/docker-clean && \
    apt-get -o Acquire::Retries=5 -o APT::Update::Error-Mode=any update && \
    xargs -a /opt/corten-environment/ubuntu-packages.lock \
      apt-get -o Acquire::Retries=5 install -y --no-install-recommends && \
    sha256sum /var/cache/apt/archives/*.deb > /opt/corten-environment/package-archives.sha256 && \
    dpkg-query -W -f='${Package}\t${Version}\n' > /opt/corten-environment/packages.tsv && \
    rm -rf /var/lib/apt/lists/*

RUN rustup target add --toolchain nightly-2026-07-21 \
    x86_64-unknown-none riscv64imac-unknown-none-elf \
    loongarch64-unknown-none-softfloat aarch64-unknown-none-softfloat

FROM development AS perf-builder
COPY cache-linux/linux-6.13.8.tar.xz /tmp/linux-6.13.8.tar.xz
RUN --mount=type=cache,target=/build/corten-perf \
    echo '259afa59d73d676bec2ae89beacd949e08d54d3f70a7f8b0a742315095751abb  /tmp/linux-6.13.8.tar.xz' | sha256sum -c - && \
    if [ ! -f /build/corten-perf/.source-complete ]; then tar -xJf /tmp/linux-6.13.8.tar.xz -C /build/corten-perf; touch /build/corten-perf/.source-complete; fi && \
    make -C /build/corten-perf/linux-6.13.8/tools/perf -j16 WERROR=0 LDFLAGS=-static NO_JEVENTS=1 \
      NO_LIBPYTHON=1 NO_LIBPERL=1 NO_LIBBPF=1 NO_LIBTRACEEVENT=1 \
      NO_LIBAUDIT=1 NO_LIBNUMA=1 NO_SLANG=1 NO_GTK2=1 \
      NO_LIBUNWIND=1 NO_DWARF=1 NO_LIBCAP=1 NO_LIBBABELTRACE=1 \
      NO_AUXTRACE=1 NO_LIBBFD=1 NO_JVMTI=1 NO_LIBCRYPTO=1 && \
    mkdir -p /opt/corten-perf && \
    cp /build/corten-perf/linux-6.13.8/tools/perf/perf /opt/corten-perf/perf && \
    /opt/corten-perf/perf version && \
    ! readelf -l /opt/corten-perf/perf | grep -q INTERP

FROM ${LEGACY_IMAGE} AS legacy
# Preserve the complete original runtime library directory at an isolated path.
# Do not overwrite the newer development base's dynamic loader or glibc.
RUN mkdir -p /opt/corten-legacy/lib /opt/corten-legacy/bin && \
    cp -aL /lib/x86_64-linux-gnu/. /opt/corten-legacy/lib/ && \
    cp -L /usr/bin/bash /opt/corten-legacy/bin/bash && \
    cp -L /usr/bin/python3 /opt/corten-legacy/bin/python3 && \
    cp -a /usr/lib/python3.10 /opt/corten-legacy/python3.10 && \
    nix-store --dump-db > /opt/corten-legacy/nix-db.export

FROM ${PAYLOAD_IMAGE} AS payload

FROM development AS artifact
COPY linux-source.lock.json payload.lock.json inventory.py validate.sh legacy-manifest.json base-manifest.json /opt/corten-environment/
COPY --from=perf-builder /opt/corten-perf/perf /opt/corten-perf/perf
COPY --from=perf-builder /tmp/linux-6.13.8.tar.xz /opt/corten-environment/sources/linux-6.13.8.tar.xz
# One payload transaction avoids repeated full-tree scans by rootless overlay
# storage. Bind mounts are read-only; only selected recovered paths are copied.
RUN --mount=type=bind,from=payload,source=/,target=/recovered,ro \
    cp -a /recovered/root/mm-scalability-benchmark /root/ && \
    cp -a /recovered/root/linux-2.6.35 /recovered/root/linux-6.13.8 /root/ && \
    cp -a /recovered/opt/corten-legacy /opt/ && \
    cp -a /recovered/nix/store/. /nix/store/ && \
    nix-store --load-db < /opt/corten-legacy/nix-db.export && \
    cp /opt/corten-perf/perf /opt/corten-legacy/bin/perf && \
    bash /opt/corten-environment/validate.sh && \
    python3 /opt/corten-environment/inventory.py --output /opt/corten-environment/payload-inventory.json \
      --check-lock /opt/corten-environment/payload.lock.json
ENV CORTEN_LEGACY_RUNTIME=/opt/corten-legacy
LABEL org.opencontainers.image.description="CortenMM corten-7 development tools with pinned original benchmark payload"
LABEL org.cortenmm.legacy.digest="sha256:093673dd262a290730f8e191d3c92c33f9f6a8c8bdb136e80ee77be2fb3d1c58"
LABEL org.cortenmm.development.digest="sha256:b2cc0b29cbd7355fc4587f3d2a2a44cac6f7e69839f023cf0f49ce2a4f1f65ed"
WORKDIR /root/asterinas
CMD ["/bin/bash"]
