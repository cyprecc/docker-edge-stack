#!/usr/bin/env bash
# Source checkout installer for a clean Debian/Ubuntu systemd VPS.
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
    'Fresh install only. Defaults: VLESS TCP 443 and private panel TCP 2087.' \
    'Installs missing apt dependencies and verified Linux binaries; no Docker,' \
    'compilers, swap, firewall, SSH or sysctl changes.'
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
# Values are written unquoted to systemd's EnvironmentFile.
[[ "$ip" =~ ^[0-9.]*$ && "$domain" =~ ^[a-zA-Z0-9.-]*$ ]] || die 'invalid IP or domain'
for port in "$vless_port" "$panel_port" "$ss_port" "$hy2_port"; do
  [[ -z "$port" ]] && continue
  [[ "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || die 'ports must be 1–65535'
done
[[ "$protocols" =~ ^(all|(vless|ss2022|hysteria2)(,(vless|ss2022|hysteria2))*)$ ]] || die 'invalid protocol selection'
[[ "$(uname -s)" == Linux && -d /run/systemd/system ]] || die 'run on a Debian/Ubuntu Linux VPS with systemd'
[[ $EUID == 0 ]] || die 'run with sudo'
command -v apt-get >/dev/null || die 'Debian/Ubuntu with apt-get is required'
case "$(uname -m)" in
  x86_64|aarch64) ;;
  *) die 'only Linux amd64 and arm64 are supported' ;;
esac
if [[ -e "$prefix" || -e "$config" || -e /var/lib/edge-stack || -e /usr/local/bin/edge-stack ]] ||
   [[ "$(systemctl show -p LoadState --value "$unit")" != not-found ]]; then
  die 'an installation or its data already exists; this installer will not overwrite it'
fi
if id edgestack >/dev/null 2>&1; then
  die 'the edgestack account already exists; refusing to reuse it on a fresh install'
fi

packages=()
for pkg in ca-certificates curl iproute2 openssl python3 qrencode unzip util-linux; do
  [[ "$(dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null || true)" == 'install ok installed' ]] || packages+=("$pkg")
done
if [[ ",$protocols," == *,ss2022,* || "$protocols" == all ]]; then
  [[ "$(dpkg-query -W -f='${Status}' xz-utils 2>/dev/null || true)" == 'install ok installed' ]] || packages+=(xz-utils)
fi
if ((${#packages[@]})); then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${packages[@]}"
fi
/usr/bin/python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || die 'Python 3.10+ is required'

# Check listeners and settings before downloading binaries or changing a unit.
rootfs="$ROOT/docker/rootfs"
app="$rootfs/usr/local/lib/edge-stack"
settings=("EDGE_PUBLIC_IP=$ip" "EDGE_DOMAIN=$domain" 'EDGE_PANEL_ACCESS=private'
          "EDGE_PROTOCOLS=$protocols" "EDGE_VLESS_PORT=$vless_port" "EDGE_PANEL_PORT=$panel_port"
          "EDGE_SS_PORT=$ss_port" "EDGE_HY2_PORT=$hy2_port")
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
install -m 0755 "$rootfs/usr/local/bin/edge" "$rootfs/usr/local/bin/edge-healthcheck" "$stage/bin/"

useradd --system --user-group --home-dir /var/lib/edge-stack --shell /usr/sbin/nologin edgestack
chmod 0755 "$stage"
mv -T -- "$stage" "$prefix"
install -d -m 0700 "$config"
(umask 077; printf '%s\n' "${settings[@]}" > "$config/edge.env")
install -m 0644 "$ROOT/native/$unit" "/etc/systemd/system/$unit"
install -m 0755 "$ROOT/native/edge-stack" /usr/local/bin/edge-stack
systemctl daemon-reload
systemctl start "$unit"
for ((attempt=0; attempt<15; attempt++)); do
  if /usr/local/bin/edge-stack health >/dev/null 2>&1; then
    systemctl enable "$unit"
    /usr/local/bin/edge-stack info
    printf '%s\n' 'Open /manage/ over the printed tunnel. Login: sudo edge-stack credentials'
    exit 0
  fi
  sleep 1
done
die 'files and data kept; inspect journalctl -u edge-stack and sudo edge-stack logs before enabling the service'
