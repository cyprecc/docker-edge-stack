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
    '          [--protocols vless,ss2022,hysteria2,singbox|all] [--vless-port PORT]' \
    '          [--panel-port PORT] [--ss-port PORT] [--hy2-port PORT] [--egress-ipv4 ADDRESS|auto]' \
    '          [--panel-allow IP_OR_CIDR] [--firewall] [--upgrade [--enable-protocols LIST]]' \
    'Debian/Ubuntu and Oracle Linux 9+ (systemd), Alpine 3.22+ (OpenRC).' \
    '--upgrade preserves settings and makes a private backup before replacing the program.' \
    '--enable-protocols adds to the running selection during an upgrade; use all for every core.' \
    '--upgrade --panel-port PORT moves only an existing direct or public panel after a port preflight.' \
    'Defaults: VLESS TCP 443 and private panel TCP 2087. A direct HTTPS domain panel uses TCP 443.' \
    'Installs distro dependencies and verified Linux binaries; no Docker or compilers.' \
    'Does not change swap, SSH or sysctl; --firewall opts into managed node rules.'
}
die() { printf 'install-native: %s\n' "$*" >&2; exit 1; }
ip= domain= protocols=vless vless_port= panel_port= ss_port= hy2_port= panel_allow= enable_protocols= egress_ipv4=
access=private firewall=0 upgrade=0 option_count=0
while (($#)); do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --firewall) firewall=1; shift ;;
    --upgrade) upgrade=1; shift ;;
    --egress-ipv4)
      [[ $# -ge 2 && "$2" =~ ^([0-9.]+|auto)$ ]] || die '--egress-ipv4 needs a local IPv4 address or auto'
      egress_ipv4="$2"; shift 2 ;;
    --enable-protocols)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "$1 needs a value"
      enable_protocols="$2"; shift 2 ;;
    --ip|--domain|--protocols|--vless-port|--panel-port|--ss-port|--hy2-port|--panel-allow)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "$1 needs a value"
      if [[ "$1" != --panel-port ]]; then option_count=$((option_count + 1)); fi
      case "$1" in
        --ip) ip="$2" ;; --domain) domain="$2" ;; --protocols) protocols="$2" ;;
        --vless-port) vless_port="$2" ;; --panel-port) panel_port="$2" ;;
        --ss-port) ss_port="$2" ;; --hy2-port) hy2_port="$2" ;;
        --panel-allow) panel_allow="$2"; access=direct ;;
      esac
      shift 2 ;;
    *) die "unknown option: $1 (use --help)" ;;
  esac
done
# These unquoted values are read by systemd or sourced by OpenRC.
[[ "$ip" =~ ^[0-9.]*$ && "$domain" =~ ^[a-zA-Z0-9.-]*$ && "$panel_allow" =~ ^[0-9A-Fa-f:.,/]*$ ]] || die 'invalid IP, domain or trusted sources'
for port in "$vless_port" "$panel_port" "$ss_port" "$hy2_port"; do
  [[ -z "$port" ]] && continue
  [[ "$port" =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || die 'ports must be 1–65535'
done
protocol_pattern='^(all|(vless|ss2022|hysteria2|singbox)(,(vless|ss2022|hysteria2|singbox))*)$'
[[ "$protocols" =~ $protocol_pattern ]] || die 'invalid protocol selection'
if [[ -n "$enable_protocols" ]]; then
  (( upgrade )) || die '--enable-protocols requires --upgrade; use --protocols for a new install'
  [[ "$enable_protocols" =~ $protocol_pattern ]] || die 'invalid protocol selection'
fi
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
  if (( ! upgrade )); then
    [[ "$(systemctl show -p LoadState --value "$unit")" == not-found ]] || die 'edge-stack.service already exists'
  fi
else
  [[ -d /run/openrc && -x /sbin/openrc-run ]] || die 'OpenRC must be running on the VPS'
  service_file=/etc/init.d/edge-stack
fi
rootfs="$ROOT/docker/rootfs"
app="$rootfs/usr/local/lib/edge-stack"
if (( upgrade )); then
  (( option_count == 0 )) || die 'use --upgrade without node address/port overrides; --panel-port changes only an existing direct or public panel'
  [[ -f "$config/edge.env" && -f "$prefix/environment" && -f "$service_file" && -d /var/lib/edge-stack ]] || die 'no installed native EdgeStack found'
  # Consult the saved deployment (old 'all' must not silently add cores).
  saved_settings="$(EDGE_DATA_DIR=/var/lib/edge-stack PYTHONDONTWRITEBYTECODE=1 \
    /usr/bin/python3 "$app/edge.py" upgrade-settings "$enable_protocols" "$panel_port")" || die 'could not validate the upgrade; previous service is unchanged'
  protocols="$(awk -F= '$1=="EDGE_PROTOCOLS" {print $2; exit}' <<<"$saved_settings")"
else
  if [[ -e "$prefix" || -L "$prefix" || -e "$config" || -e /var/lib/edge-stack ||
        -e /usr/local/bin/edge-stack || -e "$service_file" ]] || id edgestack >/dev/null 2>&1; then
    die 'an installation or its data already exists; use --upgrade if already installed'
  fi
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
egress_value="$egress_ipv4"
[[ "$egress_value" != auto ]] || egress_value=""
if (( upgrade )) && [[ -n "$egress_value" ]]; then
  EDGE_EGRESS_IPV4="$egress_value" PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 "$app/edge.py" egress-preflight
fi
settings=("EDGE_PUBLIC_IP=$ip" "EDGE_DOMAIN=$domain" "EDGE_PANEL_ACCESS=$access" "EDGE_PANEL_ALLOW=$panel_allow"
          "EDGE_PROTOCOLS=$protocols" "EDGE_VLESS_PORT=$vless_port" "EDGE_PANEL_PORT=$panel_port"
          "EDGE_SS_PORT=$ss_port" "EDGE_HY2_PORT=$hy2_port" "EDGE_INIT=$init" "EDGE_EGRESS_IPV4=$egress_value")
if (( ! upgrade )); then
  env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin "${settings[@]}" EDGE_DATA_DIR=/var/lib/edge-stack PYTHONDONTWRITEBYTECODE=1 \
    /usr/bin/python3 "$app/edge.py" install-preflight
fi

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

service_action() {
  if [[ $init == openrc ]]; then rc-service edge-stack "$1"; else systemctl "$1" "$unit"; fi
}
chmod 0755 "$stage"
if (( upgrade )); then
  backup=$(mktemp -d /opt/edge-stack-backup.XXXXXXXX)
  service_action stop
  cp -p -- "$service_file" "$backup/service"
  cp -p -- /usr/local/bin/edge-stack "$backup/cli"
  if ! tar -czf "$backup/state.tar.gz" -C / etc/edge-stack var/lib/edge-stack; then
    service_action start
    die 'backup failed; kept the previous installation'
  fi
  mv -T -- "$prefix" "$backup/program"
  printf 'Previous program, service, CLI and private state backup: %s\n' "$backup"
  (umask 077; awk -v change_egress="$egress_ipv4" -v change_panel="$panel_port" '
     $0 !~ /^EDGE_(PROTOCOLS|VLESS_PORT|SS_PORT|HY2_PORT)=/ && (change_egress == "" || $0 !~ /^EDGE_EGRESS_IPV4=/) &&
       (change_panel == "" || $0 !~ /^EDGE_PANEL_PORT=/)
   ' "$config/edge.env" > "$config/edge.env.new"
   printf '%s\n' "$saved_settings" >> "$config/edge.env.new"
   if [[ -n "$egress_ipv4" ]]; then printf 'EDGE_EGRESS_IPV4=%s\n' "$egress_value" >> "$config/edge.env.new"; fi
   mv -f "$config/edge.env.new" "$config/edge.env")
else
  if [[ $init == openrc ]]; then
    addgroup -S edgestack
    adduser -S -D -H -G edgestack -h /var/lib/edge-stack -s /sbin/nologin edgestack
  else
    useradd --system --user-group --home-dir /var/lib/edge-stack --shell /usr/sbin/nologin edgestack
  fi
  install -d -m 0700 "$config"
  (umask 077; printf '%s\n' "${settings[@]}" > "$config/edge.env")
fi
mv -T -- "$stage" "$prefix"
install -m 0755 "$ROOT/native/edge-stack" /usr/local/bin/edge-stack
if [[ $init == openrc ]]; then
  install -m 0755 "$ROOT/native/edge-stack.openrc" "$service_file"
  rc-service edge-stack start || die 'OpenRC could not start EdgeStack; installation files and any backup were kept'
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
    if (( firewall )); then bash "$ROOT/scripts/setup-firewall.sh" /var/lib/edge-stack; fi
    printf '%s\n' 'First setup code / username: sudo edge-stack credentials'
    exit 0
  fi
  sleep 1
done
die 'files and data kept; inspect edge-stack logs and your service status before enabling the service'
