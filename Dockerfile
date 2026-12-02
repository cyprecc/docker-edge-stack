# syntax=docker/dockerfile:1.7
#
# EdgeStack: Xray + Shadowsocks 2022 + Hysteria2 + sing-box + Caddy
# Multi-arch build: docker buildx build --platform linux/amd64,linux/arm64 .
#
ARG DEBIAN_RELEASE=bookworm-slim

FROM debian:${DEBIAN_RELEASE} AS fetch

ARG TARGETARCH
ARG XRAY_VERSION=26.11.9
ARG HYSTERIA_VERSION=2.14.0
ARG SHADOWSOCKS_VERSION=1.25.0
ARG CADDY_VERSION=2.11.9

COPY docker/fetch-tools.sh /tmp/fetch-tools.sh
RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl unzip xz-utils; \
    rm -rf /var/lib/apt/lists/*; \
    sh /tmp/fetch-tools.sh /out "${TARGETARCH:-}"

FROM debian:${DEBIAN_RELEASE}

ARG XRAY_VERSION=26.11.9
ARG HYSTERIA_VERSION=2.14.0
ARG SHADOWSOCKS_VERSION=1.25.0
ARG CADDY_VERSION=2.11.9
ARG SOURCE_URL=https://github.com/cyprecc/docker-edge-stack

LABEL org.opencontainers.image.title="EdgeStack" \
      org.opencontainers.image.description="Self-hosted proxy stack with a private multi-protocol console" \
      org.opencontainers.image.source="${SOURCE_URL}" \
      org.opencontainers.image.licenses="MIT AND GPL-3.0-or-later" \
      io.edgestack.panel-access="1" \
      io.edgestack.manager="3" \
      org.opencontainers.image.version="${XRAY_VERSION}-${HYSTERIA_VERSION}-${SHADOWSOCKS_VERSION}-${CADDY_VERSION}"

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=UTC \
    EDGE_DATA_DIR=/data \
    XRAY_LOCATION_ASSET=/usr/local/share/xray

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      bash ca-certificates curl iproute2 openssl procps python3 qrencode \
      supervisor tini tzdata; \
    rm -rf /var/lib/apt/lists/*; \
    install -d /usr/local/share/xray /usr/local/lib/edge-stack /data; \
    ln -sf /usr/share/zoneinfo/UTC /etc/localtime

COPY --from=fetch /out/bin/ /usr/local/bin/
COPY --from=fetch /out/share/ /usr/local/share/

COPY docker/rootfs/ /
COPY scripts/setup-firewall.sh scripts/edge-firewall.py /usr/local/share/edge-stack/host/

RUN set -eux; \
    chmod 0755 /usr/local/bin/edge-install /usr/local/bin/edge-entrypoint /usr/local/bin/edge-healthcheck \
      /usr/local/bin/edge /usr/local/bin/xray /usr/local/bin/hysteria \
      /usr/local/bin/ssserver /usr/local/bin/caddy; \
    python3 -m py_compile /usr/local/lib/edge-stack/edge.py /usr/local/lib/edge-stack/manager/*.py; \
    xray version; caddy version; hysteria version; ssserver --version; sing-box version

VOLUME ["/data"]
WORKDIR /data

# Host-network deployment uses these ports directly.  They are declarative for
# `docker run -p` users; compose.yaml uses network_mode: host.
EXPOSE 80/tcp 443/tcp 443/udp 2087/tcp 8080/tcp 8443/tcp 8443/udp 9443/tcp 9443/udp

HEALTHCHECK --interval=30s --timeout=12s --start-period=120s --retries=3 \
  CMD ["/usr/local/bin/edge-healthcheck"]

STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/edge-entrypoint"]
