#!/bin/sh
# Shared by the image build and native installer. No compilation or execution
# of downloaded code. Write only the selected executables and runtime assets.
set -eu
out=${1:?usage: fetch-tools.sh OUTPUT_DIR [ARCH] [vless,ss2022,hysteria2,singbox|all]}
arch=${2:-$(uname -m)}
protocols=${3:-all}
: "${XRAY_VERSION:=26.11.9}" "${HYSTERIA_VERSION:=2.14.0}" "${SHADOWSOCKS_VERSION:=1.25.0}" "${CADDY_VERSION:=2.11.9}"
singbox_version=1.14.7
case "$arch" in
  amd64|x86_64)
    arch=amd64; xray_asset=Xray-linux-64.zip; ss_arch=x86_64-unknown-linux-musl
    xray_sha=b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82
    hy_sha=fc25edff9948708cb00a4ff01f3bccde677660aca050133bb1ad46c6860362d2
    ss_sha=8439bf43c324b0fc273e663d0b1f8926fd8f666cbd1e0fd59b35096f0e778e92
    caddy_sha=5b8cb7faf8726a2028ad96a66e54e6e81e8f361bc6175e5d22bbd997cc5177fb
    singbox_sha=eeefe94753321ecf679d5f12e5e7c287889304be50a7185b975a55a6e900fc39 ;;
  arm64|aarch64)
    arch=arm64; xray_asset=Xray-linux-arm64-v8a.zip; ss_arch=aarch64-unknown-linux-musl
    xray_sha=64ed6858982a7f5eb85d88b811089063bd4f17561f4c8f44e0f1dc8e6f6430be
    hy_sha=e7c52241299fe85aba11e9d36e85d8d88ddbb5799ac0e33d272219d20e313bab
    ss_sha=2c24915b56a05effdab5898848bacfbcb625bc277b18febafc7a3aa45f87f3b0
    caddy_sha=5e377cff994fc9362a6fcf695c53f226cfca3a3ef85bd3a3687cf252d6310165
    singbox_sha=bac1ea2997b5483704d851bc734a88bad97843c026f3458b6440b064ecc2594f ;;
  *) echo "unsupported architecture: $arch" >&2; exit 1 ;;
esac
has() {
  case ",$protocols," in ,all,|*",$1,"*) return 0 ;; *) return 1 ;; esac
}
# The installer places TMPDIR on disk rather than a possibly RAM-backed /tmp.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
fetch() {
  curl -fsSL --retry 3 -o "$tmp/archive" "$1"
  printf '%s  %s\n' "$2" "$tmp/archive" | sha256sum -c - >/dev/null
}
mkdir -p "$out/bin"
if has vless; then
  fetch "https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION}/${xray_asset}" "$xray_sha"
  unzip -q "$tmp/archive" xray geoip.dat geosite.dat -d "$tmp"
  install -m 0755 "$tmp/xray" "$out/bin/xray"
  mkdir -p "$out/share/xray"
  install -m 0644 "$tmp/geoip.dat" "$tmp/geosite.dat" "$out/share/xray/"
  rm -f "$tmp/xray" "$tmp/geoip.dat" "$tmp/geosite.dat"
fi
if has ss2022; then
  fetch "https://github.com/shadowsocks/shadowsocks-rust/releases/download/v${SHADOWSOCKS_VERSION}/shadowsocks-v${SHADOWSOCKS_VERSION}.${ss_arch}.tar.xz" "$ss_sha"
  tar -xJf "$tmp/archive" -C "$tmp" ssserver sslocal
  install -m 0755 "$tmp/ssserver" "$tmp/sslocal" "$out/bin/"
  rm -f "$tmp/ssserver" "$tmp/sslocal"
fi
if has hysteria2; then
  fetch "https://github.com/apernet/hysteria/releases/download/app/v${HYSTERIA_VERSION}/hysteria-linux-${arch}" "$hy_sha"
  install -m 0755 "$tmp/archive" "$out/bin/hysteria"
fi
if has singbox; then
  # Static musl build also runs on Alpine; no glibc compatibility shim.
  asset="sing-box-${singbox_version}-linux-${arch}-musl"
  fetch "https://github.com/SagerNet/sing-box/releases/download/v${singbox_version}/${asset}.tar.gz" "$singbox_sha"
  tar -xzf "$tmp/archive" -C "$tmp" "$asset/sing-box" "$asset/LICENSE"
  install -m 0755 "$tmp/$asset/sing-box" "$out/bin/sing-box"
  install -d "$out/share/sing-box"
  install -m 0644 "$tmp/$asset/LICENSE" "$out/share/sing-box/"
  printf 'sing-box v%s corresponding source and build files:\nhttps://github.com/SagerNet/sing-box/tree/v%s\nhttps://github.com/SagerNet/sing-box/archive/refs/tags/v%s.tar.gz\n' \
    "$singbox_version" "$singbox_version" "$singbox_version" > "$out/share/sing-box/SOURCE"
  rm -rf -- "$tmp/$asset"
fi
fetch "https://github.com/caddyserver/caddy/releases/download/v${CADDY_VERSION}/caddy_${CADDY_VERSION}_linux_${arch}.tar.gz" "$caddy_sha"
tar -xzf "$tmp/archive" -C "$tmp" caddy
install -m 0755 "$tmp/caddy" "$out/bin/caddy"

# The native service ships pinned, pure-Python helpers. No pip/virtualenv,
# distro Supervisor service, or extra repository for the QR encoder.
if [ "${4:-}" = native ]; then
  fetch "https://files.pythonhosted.org/packages/0e/65/5e726c372da8a5e35022a94388b12252710aad0c2351699c3d76ae8dba78/supervisor-4.3.0-py2.py3-none-any.whl" \
    0bcb763fddafba410f35cbde226aa7f8514b9fb82eb05a0c85f6588d1c13f8db
  mkdir -p "$out/lib"
  unzip -q "$tmp/archive" 'supervisor/*' 'supervisor-*.dist-info/*' -d "$out/lib"
  fetch "https://files.pythonhosted.org/packages/d6/02/12c73fd423eb9577b97fc1924966b929eff7074ae6b2e15dd3d30cb9e4ae/segno-1.6.6-py3-none-any.whl" \
    28c7d081ed0cf935e0411293a465efd4d500704072cdb039778a2ab8736190c7
  unzip -q "$tmp/archive" 'segno/*' 'segno-*.dist-info/*' -d "$out/lib"
  for program in supervisord supervisorctl; do
    printf '#!/usr/bin/python3\nimport sys\nsys.path.insert(0, "/opt/edge-stack/lib")\nfrom supervisor.%s import main\nmain()\n' "$program" > "$out/bin/$program"
    chmod 0755 "$out/bin/$program"
  done
  install -m 0755 "$(dirname "$0")/../native/qrencode" "$out/bin/qrencode"
fi
