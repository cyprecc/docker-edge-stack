#!/usr/bin/env bash
# Native installer for a fresh Linux VPS.
set -Eeuo pipefail
umask 022
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
prefix=/opt/edge-stack
config=/etc/edge-stack
unit=edge-stack.service
usage() {
  printf '%s\n' "Usage: sudo bash ${EDGE_INSTALLER_NAME:-${0##*/}} [--ip PUBLIC_IPV4] [--domain DNS_NAME]" \
    '          [--protocols vless,ss2022,hysteria2|all] [--vless-port PORT]' \
    '          [--panel-port PORT] [--ss-port PORT] [--hy2-port PORT]' \
    'Fresh install: Debian/Ubuntu and Oracle Linux 9+ (systemd), Alpine 3.22+ (OpenRC).' \
    'Defaults: VLESS TCP 443 and private panel TCP 2087.' \
    'Installs distro dependencies and verified Linux binaries; no Docker or compilers.' \
    'Does not change swap, firewall, SSH or sysctl settings.'
}
die() { printf 'install-native: %s\n' "$*" >&2; exit 1; }
ip= domain= protocols=vless vless_port= panel_port= ss_port= hy2_port=
while (($#)); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --ip|--domain|--protocols|--vless-port|--panel-port|--ss-port|--hy2-port)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "$1 needs a value"
      case "$1" in
        --ip) ip="$2" ;; --domain) domain="$2" ;; --protocols) protocols="$2" ;;
        --vless-port) vless_port="$2" ;; --panel-port) panel_port="$2" ;;
        --ss-port) ss_port="$2" ;; --hy2-port) hy2_port="$2" ;;
      esac
      shift 2 ;;
    *) die "unknown option: $1 (use --help)" ;;
  esac
done
# These unquoted values are read by systemd or sourced by OpenRC.
[[ "$ip" =~ ^[0-9.]*$ && "$domain" =~ ^[a-zA-Z0-9.-]*$ ]] || die 'invalid IP or domain'
for port in "$vless_port" "$panel_port" "$ss_port" "$hy2_port"; do
  [[ -z "$port" ]] && continue
  [[ "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || die 'ports must be 1–65535'
done
[[ "$protocols" =~ ^(all|(vless|ss2022|hysteria2)(,(vless|ss2022|hysteria2))*)$ ]] || die 'invalid protocol selection'
[[ "$(uname -s)" == Linux ]] || die 'run on the Linux VPS itself'
[[ $EUID == 0 ]] || die 'run as root (or with sudo)'
case "$(uname -m)" in
  x86_64|aarch64) ;;
  *) die 'only Linux amd64 and arm64 are supported' ;;
esac
# shellcheck source=/dev/null
source /etc/os-release
init=systemd
case "${ID:-}" in
  debian|ubuntu) ;;
  ol)
    major="${VERSION_ID%%.*}"
    [[ "$major" =~ ^[0-9]+$ ]] && (( major >= 9 )) || die 'Oracle Linux 9 or newer is required' ;;
  alpine)
    IFS=. read -r major minor _ <<<"$VERSION_ID"
    [[ "$major" =~ ^[0-9]+$ && "$minor" =~ ^[0-9]+$ ]] || die 'use a stable Alpine release'
    (( major > 3 || (major == 3 && minor >= 22) )) || die 'Alpine 3.22 or newer is required'
    init=openrc ;;
  *) die 'supported: Debian, Ubuntu, Alpine 3.22+ and Oracle Linux 9+' ;;
esac
if [[ $init == systemd ]]; then
  [[ -d /run/systemd/system ]] || die 'systemd must be running on the VPS'
  service_file="/etc/systemd/system/$unit"
  [[ "$(systemctl show -p LoadState --value "$unit")" == not-found ]] || die 'edge-stack.service already exists'
else
  [[ -d /run/openrc && -x /sbin/openrc-run ]] || die 'OpenRC must be running on the VPS'
  service_file=/etc/init.d/edge-stack
fi
if [[ -e "$prefix" || -L "$prefix" || -e "$config" || -e /var/lib/edge-stack ||
      -e /usr/local/bin/edge-stack || -e "$service_file" ]]; then
  die 'an installation or its data already exists; this installer will not overwrite it'
fi
if id edgestack >/dev/null 2>&1; then
  die 'the edgestack account already exists; refusing to reuse it on a fresh install'
fi

case "$ID" in
  debian|ubuntu)
    deps=(ca-certificates curl iproute2 openssl python3 unzip util-linux)
    xz_pkg=xz-utils ;;
  alpine)
    deps=(ca-certificates curl iproute2-minimal iproute2-ss openssl python3 unzip runuser)
    xz_pkg=xz ;;
  ol)
    deps=(ca-certificates iproute openssl python3 unzip util-linux shadow-utils)
    if ! command -v curl >/dev/null; then deps+=(curl); fi
    xz_pkg=xz ;;
esac
if [[ ",$protocols," == *,ss2022,* || "$protocols" == all ]]; then
  if ! command -v xz >/dev/null; then deps+=("$xz_pkg"); fi
fi
packages=()
for pkg in "${deps[@]}"; do
  case "$ID" in
    debian|ubuntu)
      if [[ "$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)" == 'install ok installed' ]]; then continue; fi ;;
    alpine) if apk info -e "$pkg" >/dev/null 2>&1; then continue; fi ;;
    ol) if rpm -q "$pkg" >/dev/null 2>&1; then continue; fi ;;
  esac
  packages+=("$pkg")
done
if ((${#packages[@]})); then
  case "$ID" in
    debian|ubuntu)
      apt-get update
      DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${packages[@]}" ;;
    alpine) apk add --no-cache "${packages[@]}" ;;
    ol) dnf -y --setopt=install_weak_deps=False install "${packages[@]}" ;;
  esac
fi
/usr/bin/python3 -c 'import sqlite3, sys; sys.exit(sys.version_info < (3, 9))' || die 'Python 3.9+ with SQLite is required'

# Check listeners and settings before downloading binaries or changing a unit.
rootfs="$ROOT/docker/rootfs"
app="$rootfs/usr/local/lib/edge-stack"
settings=("EDGE_PUBLIC_IP=$ip" "EDGE_DOMAIN=$domain" 'EDGE_PANEL_ACCESS=private'
          "EDGE_PROTOCOLS=$protocols" "EDGE_VLESS_PORT=$vless_port" "EDGE_PANEL_PORT=$panel_port"
          "EDGE_SS_PORT=$ss_port" "EDGE_HY2_PORT=$hy2_port" "EDGE_INIT=$init")
env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin "${settings[@]}" EDGE_DATA_DIR=/var/lib/edge-stack PYTHONDONTWRITEBYTECODE=1 \
  /usr/bin/python3 "$app/edge.py" install-preflight

# Stage under /opt; /tmp may be backed by RAM on the machines this targets.
stage=$(mktemp -d /opt/.edgestack-install.XXXXXXXX)
trap 'rm -rf -- "$stage"' EXIT
env -u XRAY_VERSION -u HYSTERIA_VERSION -u SHADOWSOCKS_VERSION -u CADDY_VERSION \
  TMPDIR="$stage" sh "$ROOT/docker/fetch-tools.sh" "$stage" '' "$protocols" native
install -d "$stage/lib/manager" "$stage/share/manager"
install -m 0644 "$app/edge.py" "$stage/lib/"
install -m 0644 "$app"/manager/*.py "$stage/lib/manager/"
install -m 0644 "$rootfs/usr/share/edge-stack/panel.template.html" "$rootfs/etc/supervisord.conf" "$stage/share/"
install -m 0644 "$rootfs"/usr/share/edge-stack/manager/* "$stage/share/manager/"
install -m 0644 "$ROOT/native/environment" "$stage/environment"
install -m 0755 "$rootfs/usr/local/bin/edge" "$rootfs/usr/local/bin/edge-healthcheck" "$ROOT/native/start" "$stage/bin/"

if [[ $init == openrc ]]; then
  addgroup -S edgestack
  adduser -S -D -H -G edgestack -h /var/lib/edge-stack -s /sbin/nologin edgestack
else
  useradd --system --user-group --home-dir /var/lib/edge-stack --shell /usr/sbin/nologin edgestack
fi
chmod 0755 "$stage"
mv -T -- "$stage" "$prefix"
install -d -m 0700 "$config"
(umask 077; printf '%s\n' "${settings[@]}" > "$config/edge.env")
install -m 0755 "$ROOT/native/edge-stack" /usr/local/bin/edge-stack
if [[ $init == openrc ]]; then
  install -m 0755 "$ROOT/native/edge-stack.openrc" "$service_file"
  rc-service edge-stack start || die 'OpenRC could not start EdgeStack; installation files were kept'
else
  install -m 0644 "$ROOT/native/$unit" "$service_file"
  if [[ $ID == ol ]] && command -v restorecon >/dev/null; then
    restorecon -R "$prefix" "$config" "$service_file" /usr/local/bin/edge-stack
  fi
  systemctl daemon-reload
  systemctl start "$unit" || die 'startup failed; inspect journalctl -u edge-stack'
fi
for ((attempt=0; attempt<15; attempt++)); do
  if /usr/local/bin/edge-stack health >/dev/null 2>&1; then
    if [[ $init == openrc ]]; then rc-update add edge-stack default; else systemctl enable "$unit"; fi
    /usr/local/bin/edge-stack info
    printf '%s\n' 'Open /manage/ over the printed tunnel. Login: edge-stack credentials (run as root or with sudo).'
    exit 0
  fi
  sleep 1
done
die 'files and data kept; inspect edge-stack logs and your service status before enabling the service'
