# syntax=docker/dockerfile:1.7
#
# EdgeStack: Xray (VLESS REALITY) + Shadowsocks 2022 + Hysteria2 + Caddy
# Multi-arch build: docker buildx build --platform linux/amd64,linux/arm64 .
#
ARG DEBIAN_RELEASE=bookworm-slim

FROM debian:${DEBIAN_RELEASE} AS fetch

ARG TARGETARCH
ARG XRAY_VERSION=26.11.9
ARG HYSTERIA_VERSION=2.14.0
ARG SHADOWSOCKS_VERSION=1.25.0
ARG CADDY_VERSION=2.11.9

RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl unzip xz-utils; \
    rm -rf /var/lib/apt/lists/*; \
    mkdir -p /out/xray /out/ss /out/caddy; \
    arch="${TARGETARCH:-}"; \
    if [ -z "${arch}" ]; then \
      case "$(uname -m)" in \
        x86_64|amd64) arch=amd64 ;; \
        aarch64|arm64) arch=arm64 ;; \
        *) echo "unsupported host architecture: $(uname -m)" >&2; exit 1 ;; \
      esac; \
    fi; \
    case "${arch}" in \
      amd64) \
        xray_asset="Xray-linux-64.zip"; \
        xray_sha="b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82"; \
        hy_asset="hysteria-linux-amd64"; \
        hy_sha="fc25edff9948708cb00a4ff01f3bccde677660aca050133bb1ad46c6860362d2"; \
        ss_arch="x86_64-unknown-linux-musl"; \
        ss_sha="8439bf43c324b0fc273e663d0b1f8926fd8f666cbd1e0fd59b35096f0e778e92"; \
        caddy_arch="amd64"; \
        caddy_sha="5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb" \
        ;; \
      arm64) \
        xray_asset="Xray-linux-arm64-v8a.zip"; \
        xray_sha="64ed6858982a7f5eb85d88b811089063bd4f17561f4c8f44e0f1dc8e6f6430be"; \
        hy_asset="hysteria-linux-arm64"; \
        hy_sha="e7c52241299fe85aba11e9d36e85d8d88ddbb5799ac0e33d272219d20e313bab"; \
        ss_arch="aarch64-unknown-linux-musl"; \
        ss_sha="2c24915b56a05effdab5898848bacfbcb625bc277b18febafc7a3aa45f87f3b0"; \
        caddy_arch="arm64"; \
        caddy_sha="5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165" \
        ;; \
      *) echo "unsupported architecture: ${arch}" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 5 --retry-delay 2 -o /tmp/xray.zip \
      "https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION}/${xray_asset}"; \
    echo "${xray_sha}  /tmp/xray.zip" | sha256sum -c -; \
    unzip -q /tmp/xray.zip -d /out/xray; \
    curl -fsSL --retry 5 --retry-delay 2 -o /tmp/hysteria \
      "https://github.com/apernet/hysteria/releases/download/app/v${HYSTERIA_VERSION}/${hy_asset}"; \
    echo "${hy_sha}  /tmp/hysteria" | sha256sum -c -; \
    install -m 0755 /tmp/hysteria /out/hysteria; \
    ss_file="shadowsocks-v${SHADOWSOCKS_VERSION}.${ss_arch}.tar.xz"; \
    curl -fsSL --retry 5 --retry-delay 2 -o "/tmp/${ss_file}" \
      "https://github.com/shadowsocks/shadowsocks-rust/releases/download/v${SHADOWSOCKS_VERSION}/${ss_file}"; \
    echo "${ss_sha}  /tmp/${ss_file}" | sha256sum -c -; \
    tar -xJf "/tmp/${ss_file}" -C /out/ss; \
    caddy_file="caddy_${CADDY_VERSION}_linux_${caddy_arch}.tar.gz"; \
    curl -fsSL --retry 5 --retry-delay 2 -o "/tmp/${caddy_file}" \
      "https://github.com/caddyserver/caddy/releases/download/v${CADDY_VERSION}/${caddy_file}"; \
    echo "${caddy_sha}  /tmp/${caddy_file}" | sha256sum -c -; \
    tar -xzf "/tmp/${caddy_file}" -C /out/caddy; \
    test -x /out/xray/xray; \
    test -x /out/hysteria; \
    test -x /out/ss/ssserver; \
    test -x /out/caddy/caddy

FROM debian:${DEBIAN_RELEASE}

ARG XRAY_VERSION=26.11.9
ARG HYSTERIA_VERSION=2.14.0
ARG SHADOWSOCKS_VERSION=1.25.0
ARG CADDY_VERSION=2.11.9
ARG SOURCE_URL=https://github.com/OWNER/edge-stack

LABEL org.opencontainers.image.title="EdgeStack" \
      org.opencontainers.image.description="VLESS REALITY + Shadowsocks 2022 + Hysteria2 + Caddy with a private panel" \
      org.opencontainers.image.source="${SOURCE_URL}" \
      org.opencontainers.image.licenses="MIT" \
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

COPY --from=fetch /out/xray/xray /usr/local/bin/xray
COPY --from=fetch /out/xray/geoip.dat /usr/local/share/xray/geoip.dat
COPY --from=fetch /out/xray/geosite.dat /usr/local/share/xray/geosite.dat
COPY --from=fetch /out/hysteria /usr/local/bin/hysteria
COPY --from=fetch /out/ss/ssserver /usr/local/bin/ssserver
COPY --from=fetch /out/caddy/caddy /usr/local/bin/caddy

COPY docker/rootfs/ /

RUN set -eux; \
    chmod 0755 /usr/local/bin/edge-entrypoint /usr/local/bin/edge-healthcheck \
      /usr/local/bin/edge /usr/local/bin/xray /usr/local/bin/hysteria \
      /usr/local/bin/ssserver /usr/local/bin/caddy; \
    python3 -m py_compile /usr/local/lib/edge-stack/edge.py; \
    xray version; caddy version; hysteria version; ssserver --version

VOLUME ["/data"]
WORKDIR /data

# Host-network deployment uses these ports directly.  They are declarative for
# `docker run -p` users; compose.yaml uses network_mode: host.
EXPOSE 80/tcp 443/tcp 443/udp 2087/tcp 8080/tcp 8443/tcp 8443/udp 9443/tcp 9443/udp

HEALTHCHECK --interval=30s --timeout=12s --start-period=120s --retries=3 \
  CMD ["/usr/local/bin/edge-healthcheck"]

STOPSIGNAL SIGTERM
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/edge-entrypoint"]
