#!/usr/bin/env bash
# EdgeStack one-click host deployment.
#
# The script is intentionally explicit: it detects the public IP, checks ports,
# optionally wires host Nginx for ACME HTTP-01 forwarding, applies idempotent
# host hardening (skippable with --no-hardening), then builds and starts the
# single EdgeStack container.
set -Eeuo pipefail
IFS=$'\n\t'

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
ENV_FILE="$ROOT/.env"
DATA_DIR="$ROOT/data"
NGINX_SNIPPET="/etc/nginx/snippets/edge-stack-acme.conf"
NGINX_DEDICATED="/etc/nginx/conf.d/00-edge-stack-acme.conf"
COMPOSE=()

if [[ -t 1 ]]; then
  C_RESET=$'\033[0m'; C_BOLD=$'\033[1m'; C_GREEN=$'\033[32m'
  C_YELLOW=$'\033[33m'; C_RED=$'\033[31m'; C_CYAN=$'\033[36m'
else
  C_RESET=""; C_BOLD=""; C_GREEN=""; C_YELLOW=""; C_RED=""; C_CYAN=""
fi

log()  { printf '%s[edge-stack]%s %s\n' "$C_CYAN" "$C_RESET" "$*"; }
ok()   { printf '%s[ ok ]%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn() { printf '%s[warn]%s %s\n' "$C_YELLOW" "$C_RESET" "$*" >&2; }
die()  { printf '%s[error]%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; exit 1; }

trap 'printf "%s[error]%s deploy failed at line %s\n" "$C_RED" "$C_RESET" "$LINENO" >&2' ERR

usage() {
  cat <<'EOF'
EdgeStack deployer

Usage:
  sudo ./deploy.sh [options]

Public entry:
  --domain DOMAIN          Enable Caddy + ACME HTTPS mode for this domain
  --email EMAIL            ACME account email
  --ip IP                  Override public IP detection
  --panel-port PORT        Panel port (domain default 8443, IP default 2087)
  --vless-port PORT        VLESS REALITY TCP port (default 443)
  --ss-port PORT           Shadowsocks 2022 TCP+UDP port (domain 9443, IP 8443)
  --hy2-port PORT          Hysteria2 UDP port (default 443)
  --caddy-port PORT        Caddy ACME HTTP port (domain 80, or 8080 behind Nginx)
  --panel-user USER        Panel Basic Auth user (default admin)
  --panel-password PASS    Panel password (default: generated)
  --sni HOST               REALITY camouflage SNI (default www.quadranet.com)
  --dest HOST:PORT         REALITY destination (default www.quadranet.com:443)
  --node-prefix NAME       Node name prefix (default EDGE)
  --location TEXT          Panel location label (default SELF-HOSTED)
  --brand NAME             Panel brand (default EDGE)

Host Nginx:
  --nginx auto|yes|no      auto: use forwarding only when Nginx owns port 80
  --nginx-force            Write a dedicated :80 block even if the domain is
                           referenced by another Nginx server block

Behaviour:
  --non-interactive        Never prompt; use flags, .env and safe defaults
  --reconfigure            Prompt again using the current .env as defaults
  --no-hardening           Skip BBR/sysctl/swap/fail2ban/SSH hardening
  --hardening              Force host hardening
  --install-docker         Install Docker when it is missing
  --image IMAGE            Use a published image instead of local build
  --no-build               Do not build; pull/use EDGE_IMAGE
  --staging                Use Let's Encrypt staging ACME directory
  --dry-run                Print the resolved plan without changing anything
  --skip-dns-check         Do not warn about a missing/wrong DNS A record
  --help                   Show this help

Examples:
  sudo ./deploy.sh
  sudo ./deploy.sh --domain edge.example.com --email admin@example.com
  sudo ./deploy.sh --domain edge.example.com --nginx auto --no-hardening
  sudo ./deploy.sh --non-interactive --domain edge.example.com \
       --email admin@example.com --install-docker
EOF
}

# ------------------------------------------------------------------ arguments
OPT_DOMAIN=""; OPT_DOMAIN_SET=0
OPT_EMAIL=""; OPT_EMAIL_SET=0
OPT_IP=""; OPT_IP_SET=0
OPT_PANEL_PORT=""; OPT_PANEL_PORT_SET=0
OPT_VLESS_PORT=""; OPT_VLESS_PORT_SET=0
OPT_SS_PORT=""; OPT_SS_PORT_SET=0
OPT_HY2_PORT=""; OPT_HY2_PORT_SET=0
OPT_CADDY_PORT=""; OPT_CADDY_PORT_SET=0
OPT_PANEL_USER=""; OPT_PANEL_USER_SET=0
OPT_PANEL_PASSWORD=""; OPT_PANEL_PASSWORD_SET=0
OPT_SNI=""; OPT_SNI_SET=0
OPT_DEST=""; OPT_DEST_SET=0
OPT_PREFIX=""; OPT_PREFIX_SET=0
OPT_LOCATION=""; OPT_LOCATION_SET=0
OPT_BRAND=""; OPT_BRAND_SET=0
OPT_NGINX="auto"
OPT_NGINX_FORCE=0
OPT_HARDENING=""
OPT_INSTALL_DOCKER=0
OPT_NON_INTERACTIVE=0
OPT_RECONFIGURE=0
OPT_IMAGE=""; OPT_IMAGE_SET=0
OPT_NO_BUILD=0
OPT_STAGING=0
OPT_DRY_RUN=0
OPT_SKIP_DNS_CHECK=0
OPT_ACME_CA=""; OPT_ACME_CA_SET=0

while (($#)); do
  case "$1" in
    --domain) OPT_DOMAIN="${2:-}"; OPT_DOMAIN_SET=1; shift 2 ;;
    --domain=*) OPT_DOMAIN="${1#*=}"; OPT_DOMAIN_SET=1; shift ;;
    --email) OPT_EMAIL="${2:-}"; OPT_EMAIL_SET=1; shift 2 ;;
    --email=*) OPT_EMAIL="${1#*=}"; OPT_EMAIL_SET=1; shift ;;
    --ip) OPT_IP="${2:-}"; OPT_IP_SET=1; shift 2 ;;
    --ip=*) OPT_IP="${1#*=}"; OPT_IP_SET=1; shift ;;
    --panel-port) OPT_PANEL_PORT="${2:-}"; OPT_PANEL_PORT_SET=1; shift 2 ;;
    --panel-port=*) OPT_PANEL_PORT="${1#*=}"; OPT_PANEL_PORT_SET=1; shift ;;
    --vless-port) OPT_VLESS_PORT="${2:-}"; OPT_VLESS_PORT_SET=1; shift 2 ;;
    --vless-port=*) OPT_VLESS_PORT="${1#*=}"; OPT_VLESS_PORT_SET=1; shift ;;
    --ss-port) OPT_SS_PORT="${2:-}"; OPT_SS_PORT_SET=1; shift 2 ;;
    --ss-port=*) OPT_SS_PORT="${1#*=}"; OPT_SS_PORT_SET=1; shift ;;
    --hy2-port) OPT_HY2_PORT="${2:-}"; OPT_HY2_PORT_SET=1; shift 2 ;;
    --caddy-port) OPT_CADDY_PORT="${2:-}"; OPT_CADDY_PORT_SET=1; shift 2 ;;
    --hy2-port=*) OPT_HY2_PORT="${1#*=}"; OPT_HY2_PORT_SET=1; shift ;;
    --caddy-port=*) OPT_CADDY_PORT="${1#*=}"; OPT_CADDY_PORT_SET=1; shift ;;
    --panel-user) OPT_PANEL_USER="${2:-}"; OPT_PANEL_USER_SET=1; shift 2 ;;
    --panel-user=*) OPT_PANEL_USER="${1#*=}"; OPT_PANEL_USER_SET=1; shift ;;
    --panel-password) OPT_PANEL_PASSWORD="${2:-}"; OPT_PANEL_PASSWORD_SET=1; shift 2 ;;
    --panel-password=*) OPT_PANEL_PASSWORD="${1#*=}"; OPT_PANEL_PASSWORD_SET=1; shift ;;
    --sni) OPT_SNI="${2:-}"; OPT_SNI_SET=1; shift 2 ;;
    --sni=*) OPT_SNI="${1#*=}"; OPT_SNI_SET=1; shift ;;
    --dest) OPT_DEST="${2:-}"; OPT_DEST_SET=1; shift 2 ;;
    --dest=*) OPT_DEST="${1#*=}"; OPT_DEST_SET=1; shift ;;
    --node-prefix) OPT_PREFIX="${2:-}"; OPT_PREFIX_SET=1; shift 2 ;;
    --node-prefix=*) OPT_PREFIX="${1#*=}"; OPT_PREFIX_SET=1; shift ;;
    --location) OPT_LOCATION="${2:-}"; OPT_LOCATION_SET=1; shift 2 ;;
    --location=*) OPT_LOCATION="${1#*=}"; OPT_LOCATION_SET=1; shift ;;
    --brand) OPT_BRAND="${2:-}"; OPT_BRAND_SET=1; shift 2 ;;
    --brand=*) OPT_BRAND="${1#*=}"; OPT_BRAND_SET=1; shift ;;
    --nginx) OPT_NGINX="${2:-auto}"; shift 2 ;;
    --nginx=*) OPT_NGINX="${1#*=}"; shift ;;
    --nginx-force) OPT_NGINX_FORCE=1; shift ;;
    --no-hardening) OPT_HARDENING=0; shift ;;
    --hardening) OPT_HARDENING=1; shift ;;
    --install-docker) OPT_INSTALL_DOCKER=1; shift ;;
    --non-interactive) OPT_NON_INTERACTIVE=1; shift ;;
    --reconfigure) OPT_RECONFIGURE=1; shift ;;
    --image) OPT_IMAGE="${2:-}"; OPT_IMAGE_SET=1; shift 2 ;;
    --image=*) OPT_IMAGE="${1#*=}"; OPT_IMAGE_SET=1; shift ;;
    --no-build) OPT_NO_BUILD=1; shift ;;
    --staging) OPT_STAGING=1; shift ;;
    --acme-ca) OPT_ACME_CA="${2:-}"; OPT_ACME_CA_SET=1; shift 2 ;;
    --acme-ca=*) OPT_ACME_CA="${1#*=}"; OPT_ACME_CA_SET=1; shift ;;
    --dry-run) OPT_DRY_RUN=1; shift ;;
    --skip-dns-check) OPT_SKIP_DNS_CHECK=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (use --help)" ;;
  esac
done

[[ $EUID -eq 0 ]] || die "run as root: sudo ./deploy.sh"

# Load previous values as defaults, then apply command-line overrides.
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

ENV_EXISTS=0
[[ -f "$ENV_FILE" ]] && ENV_EXISTS=1

DOMAIN="${EDGE_DOMAIN:-}"
ACME_EMAIL="${EDGE_ACME_EMAIL:-}"
PUBLIC_IP="${EDGE_PUBLIC_IP:-}"
PANEL_PORT="${EDGE_PANEL_PORT:-}"
VLESS_PORT="${EDGE_VLESS_PORT:-}"
SS_PORT="${EDGE_SS_PORT:-}"
HY2_PORT="${EDGE_HY2_PORT:-}"
CADDY_HTTP_PORT="${EDGE_CADDY_HTTP_PORT:-}"
PANEL_USER="${EDGE_PANEL_USER:-admin}"
PANEL_PASSWORD="${EDGE_PANEL_PASSWORD:-}"
SNI="${EDGE_SNI:-www.quadranet.com}"
DEST="${EDGE_REALITY_DEST:-www.quadranet.com:443}"
PREFIX="${EDGE_NODE_PREFIX:-EDGE}"
LOCATION="${EDGE_LOCATION:-SELF-HOSTED}"
BRAND="${EDGE_BRAND:-EDGE}"
IMAGE="${EDGE_IMAGE:-edge-stack:local}"
ACME_CA="${EDGE_ACME_CA:-}"
TZ_VALUE="${TZ:-UTC}"
HARDENING="${EDGE_ENABLE_HARDENING:-1}"
SSH_DISABLE_PASSWORD="${EDGE_SSH_DISABLE_PASSWORD:-0}"
SWAP_SIZE="${EDGE_SWAP_SIZE:-2G}"

PANEL_PORT_EXPLICIT=0; [[ -n "${EDGE_PANEL_PORT:-}" ]] && PANEL_PORT_EXPLICIT=1
VLESS_PORT_EXPLICIT=0; [[ -n "${EDGE_VLESS_PORT:-}" ]] && VLESS_PORT_EXPLICIT=1
SS_PORT_EXPLICIT=0; [[ -n "${EDGE_SS_PORT:-}" ]] && SS_PORT_EXPLICIT=1
HY2_PORT_EXPLICIT=0; [[ -n "${EDGE_HY2_PORT:-}" ]] && HY2_PORT_EXPLICIT=1

[[ $OPT_DOMAIN_SET -eq 1 ]] && { DOMAIN="$OPT_DOMAIN"; }
[[ $OPT_EMAIL_SET -eq 1 ]] && ACME_EMAIL="$OPT_EMAIL"
[[ $OPT_IP_SET -eq 1 ]] && PUBLIC_IP="$OPT_IP"
[[ $OPT_PANEL_PORT_SET -eq 1 ]] && { PANEL_PORT="$OPT_PANEL_PORT"; PANEL_PORT_EXPLICIT=1; }
[[ $OPT_VLESS_PORT_SET -eq 1 ]] && { VLESS_PORT="$OPT_VLESS_PORT"; VLESS_PORT_EXPLICIT=1; }
[[ $OPT_SS_PORT_SET -eq 1 ]] && { SS_PORT="$OPT_SS_PORT"; SS_PORT_EXPLICIT=1; }
[[ $OPT_HY2_PORT_SET -eq 1 ]] && { HY2_PORT="$OPT_HY2_PORT"; HY2_PORT_EXPLICIT=1; }
[[ $OPT_CADDY_PORT_SET -eq 1 ]] && CADDY_HTTP_PORT="$OPT_CADDY_PORT"
[[ $OPT_PANEL_USER_SET -eq 1 ]] && PANEL_USER="$OPT_PANEL_USER"
[[ $OPT_PANEL_PASSWORD_SET -eq 1 ]] && PANEL_PASSWORD="$OPT_PANEL_PASSWORD"
[[ $OPT_SNI_SET -eq 1 ]] && SNI="$OPT_SNI"
[[ $OPT_DEST_SET -eq 1 ]] && DEST="$OPT_DEST"
[[ $OPT_PREFIX_SET -eq 1 ]] && PREFIX="$OPT_PREFIX"
[[ $OPT_LOCATION_SET -eq 1 ]] && LOCATION="$OPT_LOCATION"
[[ $OPT_BRAND_SET -eq 1 ]] && BRAND="$OPT_BRAND"
[[ $OPT_IMAGE_SET -eq 1 ]] && IMAGE="$OPT_IMAGE"
[[ $OPT_ACME_CA_SET -eq 1 ]] && ACME_CA="$OPT_ACME_CA"
[[ $OPT_STAGING -eq 1 ]] && ACME_CA="https://acme-staging-v02.api.letsencrypt.org/directory"
[[ -n "$OPT_HARDENING" ]] && HARDENING="$OPT_HARDENING"

INTERACTIVE=1
[[ $OPT_NON_INTERACTIVE -eq 1 || ! -t 0 || ! -t 1 ]] && INTERACTIVE=0

if [[ $ENV_EXISTS -eq 1 && $OPT_RECONFIGURE -eq 0 && $INTERACTIVE -eq 1 ]]; then
  printf '%sReconfigure the existing deployment?%s [y/N] ' "$C_BOLD" "$C_RESET"
  read -r answer
  case "$answer" in
    y|Y|yes|YES) OPT_RECONFIGURE=1 ;;
    *) ;;
  esac
fi

ASK_CONFIG=0
if [[ $ENV_EXISTS -eq 0 || $OPT_RECONFIGURE -eq 1 ]]; then ASK_CONFIG=1; fi

if [[ $INTERACTIVE -eq 1 && $ASK_CONFIG -eq 1 ]]; then
  if [[ $OPT_DOMAIN_SET -eq 0 ]]; then
    printf 'Domain (leave empty for IP + HTTP panel mode) [%s]: ' "$DOMAIN"
    read -r answer
    DOMAIN="${answer:-$DOMAIN}"
  fi
  DOMAIN="${DOMAIN,,}"
  DOMAIN="${DOMAIN%.}"
  if [[ -n "$DOMAIN" && $OPT_EMAIL_SET -eq 0 ]]; then
    printf 'ACME email [%s]: ' "$ACME_EMAIL"
    read -r answer
    ACME_EMAIL="${answer:-$ACME_EMAIL}"
  fi
fi

DOMAIN="${DOMAIN,,}"
DOMAIN="${DOMAIN%.}"
if [[ -n "$DOMAIN" ]]; then
  [[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ ]] \
    || die "invalid domain: $DOMAIN"
  [[ -z "$ACME_EMAIL" || "$ACME_EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] \
    || die "invalid ACME email: $ACME_EMAIL"
fi

# Recompute mode-dependent defaults only when the user has not pinned a port.
if [[ $PANEL_PORT_EXPLICIT -eq 0 ]]; then
  if [[ -n "$DOMAIN" ]]; then PANEL_PORT=8443; else PANEL_PORT=2087; fi
fi
if [[ $SS_PORT_EXPLICIT -eq 0 ]]; then
  if [[ -n "$DOMAIN" ]]; then SS_PORT=9443; else SS_PORT=8443; fi
fi
[[ -z "$VLESS_PORT" ]] && VLESS_PORT=443
[[ -z "$HY2_PORT" ]] && HY2_PORT=443
[[ -z "$PANEL_PORT" ]] && PANEL_PORT=8443

if [[ $INTERACTIVE -eq 1 && $ASK_CONFIG -eq 1 ]]; then
  [[ $OPT_PANEL_PORT_SET -eq 0 ]] && { printf 'Panel port [%s]: ' "$PANEL_PORT"; read -r answer; PANEL_PORT="${answer:-$PANEL_PORT}"; PANEL_PORT_EXPLICIT=1; }
  [[ $OPT_VLESS_PORT_SET -eq 0 ]] && { printf 'VLESS REALITY TCP port [%s]: ' "$VLESS_PORT"; read -r answer; VLESS_PORT="${answer:-$VLESS_PORT}"; VLESS_PORT_EXPLICIT=1; }
  [[ $OPT_SS_PORT_SET -eq 0 ]] && { printf 'Shadowsocks TCP+UDP port [%s]: ' "$SS_PORT"; read -r answer; SS_PORT="${answer:-$SS_PORT}"; SS_PORT_EXPLICIT=1; }
  [[ $OPT_HY2_PORT_SET -eq 0 ]] && { printf 'Hysteria2 UDP port [%s]: ' "$HY2_PORT"; read -r answer; HY2_PORT="${answer:-$HY2_PORT}"; HY2_PORT_EXPLICIT=1; }
  if [[ $OPT_PANEL_PASSWORD_SET -eq 0 ]]; then
    printf 'Panel password (leave empty to generate a new one): '
    read -r -s answer; printf '\n'
    [[ -n "$answer" ]] && PANEL_PASSWORD="$answer"
  fi
fi

# Public IP detection. This stays local: no third-party "what is my IP" API is
# contacted. If the address is ambiguous, pass --ip explicitly.
public_ipv4() {
  python3 - "$1" <<'PY'
import ipaddress
import sys

try:
    ip = ipaddress.ip_address(sys.argv[1])
except ValueError:
    raise SystemExit(1)
if ip.version != 4:
    raise SystemExit(1)
documentation = (
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
)
if any(ip in net for net in documentation):
    raise SystemExit(0)
raise SystemExit(0 if ip.is_global and not ip.is_multicast else 1)
PY
}

detect_ip() {
  local candidate=""
  candidate="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
  if [[ -n "$candidate" ]] && ! public_ipv4 "$candidate"; then
    candidate=""
  fi
  if [[ -z "$candidate" ]]; then
    candidate="$(hostname -I 2>/dev/null | tr ' ' '\n' | python3 -c '
import ipaddress
import sys
for line in sys.stdin:
    value = line.strip()
    if not value:
        continue
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        continue
    if ip.version != 4 or ip.is_loopback or ip.is_link_local or ip.is_private:
        continue
    print(value)
    break
' || true)"
  fi
  printf '%s' "$candidate"
}

if [[ -z "$PUBLIC_IP" ]]; then PUBLIC_IP="$(detect_ip)"; fi
if [[ $INTERACTIVE -eq 1 && $ASK_CONFIG -eq 1 && $OPT_IP_SET -eq 0 ]]; then
  printf 'Public IPv4 address [%s]: ' "$PUBLIC_IP"
  read -r answer
  PUBLIC_IP="${answer:-$PUBLIC_IP}"
fi
[[ -n "$PUBLIC_IP" ]] || die "could not detect public IP; pass --ip"
if ! public_ipv4 "$PUBLIC_IP"; then
  die "invalid or non-public IPv4 address: $PUBLIC_IP (use --ip)"
fi

if [[ -n "$DOMAIN" ]]; then
  if ! python3 - "$DOMAIN" "$PUBLIC_IP" <<'PY'
import socket, sys
domain, ip = sys.argv[1], sys.argv[2]
try:
    infos = socket.getaddrinfo(domain, None, socket.AF_INET, socket.SOCK_STREAM)
except OSError:
    print(f"DNS lookup failed for {domain}", file=sys.stderr)
    raise SystemExit(1)
addresses = {info[4][0] for info in infos}
if ip not in addresses:
    print(f"{domain} resolves to {sorted(addresses)}, not {ip}", file=sys.stderr)
    raise SystemExit(1)
PY
  then
    if [[ $OPT_SKIP_DNS_CHECK -eq 1 ]]; then
      warn "DNS check ignored; ACME will fail until the A record points to $PUBLIC_IP"
    else
      die "DNS check failed; create the A record or rerun with --skip-dns-check"
    fi
  fi
fi

[[ "$PANEL_USER" =~ ^[A-Za-z0-9_.@-]{1,64}$ ]] || die "invalid panel user"
for pair in "panel:$PANEL_PORT" "vless:$VLESS_PORT" "ss:$SS_PORT" "hy2:$HY2_PORT"; do
  name="${pair%%:*}"; value="${pair#*:}"
  [[ "$value" =~ ^[0-9]+$ ]] || die "$name port must be numeric"
  (( value >= 1 && value <= 65535 )) || die "$name port out of range"
done
if [[ -n "$CADDY_HTTP_PORT" ]]; then
  [[ "$CADDY_HTTP_PORT" =~ ^[0-9]+$ ]] || die "caddy port must be numeric"
  (( CADDY_HTTP_PORT >= 1 && CADDY_HTTP_PORT <= 65535 )) || die "caddy port out of range"
fi
[[ "$PANEL_PORT" != "$VLESS_PORT" && "$PANEL_PORT" != "$SS_PORT" ]] || die "panel/VLESS/SS TCP ports must be distinct"
[[ "$VLESS_PORT" != "$SS_PORT" ]] || die "VLESS and SS TCP ports must be distinct"
if [[ "$HY2_PORT" != "$VLESS_PORT" && ( "$HY2_PORT" == "$PANEL_PORT" || "$HY2_PORT" == "$SS_PORT" ) ]]; then
  die "Hysteria2 UDP port conflicts with panel/SS"
fi

if [[ -z "$PANEL_PASSWORD" ]]; then PANEL_PASSWORD="$(openssl rand -hex 12)"; fi
(( ${#PANEL_PASSWORD} >= 8 )) || die "panel password must be at least 8 characters"
[[ "$PANEL_PASSWORD" != *$'\n'* && "$PANEL_PASSWORD" != *$'\r'* ]] || die "panel password must not contain newlines"
if [[ "$PANEL_PASSWORD" == *'`'* && "$PANEL_PASSWORD" == *"'"* ]]; then
  die "panel password cannot contain both a backtick and a single quote"
fi

# Keep generated secrets stable across reruns.
UUID_VALUE="${EDGE_UUID:-$(cat /proc/sys/kernel/random/uuid)}"
SS_PASSWORD_VALUE="${EDGE_SS_PASSWORD:-$(openssl rand -base64 16)}"
HY2_PASSWORD_VALUE="${EDGE_HY2_PASSWORD:-$(openssl rand -hex 24)}"
HY2_OBFS_VALUE="${EDGE_HY2_OBFS_PASSWORD:-$(openssl rand -hex 16)}"
SUB_TOKEN_VALUE="${EDGE_SUB_TOKEN:-$(openssl rand -hex 16)}"
SHORT_ID_VALUE="${EDGE_SHORT_ID:-}"
REALITY_PRIVATE_VALUE="${EDGE_REALITY_PRIVATE:-}"
REALITY_PUBLIC_VALUE="${EDGE_REALITY_PUBLIC:-}"

# ------------------------------------------------------------ docker detection
install_docker() {
  log "Docker is missing; attempting installation"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2 \
      || DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-plugin \
      || true
  fi
  if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    warn "distribution packages did not provide Docker Compose; using get.docker.com"
    curl -fsSL --retry 3 https://get.docker.com -o /tmp/edge-stack-get-docker.sh
    sh /tmp/edge-stack-get-docker.sh
    rm -f /tmp/edge-stack-get-docker.sh
  fi
  systemctl enable --now docker >/dev/null 2>&1 || service docker start >/dev/null 2>&1 || true
  docker info >/dev/null 2>&1 || die "Docker daemon is not running"
}

if [[ $OPT_DRY_RUN -eq 0 ]]; then
  if ! command -v docker >/dev/null 2>&1; then
    if [[ $OPT_INSTALL_DOCKER -eq 1 ]]; then
      install_docker
    elif [[ $INTERACTIVE -eq 1 ]]; then
      printf 'Docker is not installed. Install it now? [Y/n] '
      read -r answer
      case "$answer" in
        n|N|no|NO) die "install Docker first, or rerun with --install-docker" ;;
        *) install_docker ;;
      esac
    else
      die "Docker is missing; rerun with --install-docker or install it manually"
    fi
  fi
  if docker compose version >/dev/null 2>&1; then
    COMPOSE=(docker compose)
  elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE=(docker-compose)
  else
    die "Docker Compose v2 is not available"
  fi
fi

# Stop our own container before probing ports. This makes reruns idempotent.
if [[ $OPT_DRY_RUN -eq 0 ]] && command -v docker >/dev/null 2>&1; then
  if docker ps -q -f 'name=^/edge-stack$' 2>/dev/null | grep -q .; then
    log "stopping the existing edge-stack container for port checks"
    docker stop edge-stack >/dev/null 2>&1 || true
  fi
fi

# ------------------------------------------------------------------- port logic
port_in_use() {
  local port="$1" proto="$2"
  if [[ "$proto" == "udp" ]]; then
    ss -H -lnu "sport = :$port" 2>/dev/null | grep -q .
  else
    ss -H -lnt "sport = :$port" 2>/dev/null | grep -q .
  fi
}

port_owner() {
  local port="$1"
  ss -H -lntup "sport = :$port" 2>/dev/null | head -n 2 || true
}

port_80_nginx=0
if [[ -n "$DOMAIN" ]] && port_in_use 80 tcp; then
  if port_owner 80 | grep -qi nginx; then
    port_80_nginx=1
  fi
fi

nginx_present=0
if command -v nginx >/dev/null 2>&1; then
  if systemctl is-active --quiet nginx 2>/dev/null || pgrep -x nginx >/dev/null 2>&1; then
    nginx_present=1
  fi
fi

NGINX_FORWARD=0
if [[ -n "$DOMAIN" ]]; then
  case "$OPT_NGINX" in
    auto)
      if [[ $port_80_nginx -eq 1 ]]; then NGINX_FORWARD=1; fi
      ;;
    yes)
      [[ $nginx_present -eq 1 ]] || die "--nginx yes requires an active host Nginx"
      NGINX_FORWARD=1
      ;;
    no)
      if [[ $port_80_nginx -eq 1 ]]; then
        die "port 80 is owned by host Nginx; remove --nginx no or use --nginx auto"
      fi
      ;;
    *) die "--nginx must be auto, yes or no" ;;
  esac
  if [[ $NGINX_FORWARD -eq 0 && $port_80_nginx -eq 1 ]]; then
    die "port 80 is owned by host Nginx; enable Nginx forwarding (--nginx auto)"
  fi
  if [[ $NGINX_FORWARD -eq 0 ]] && port_in_use 80 tcp; then
    die "port 80 is occupied by a non-Nginx process; Caddy needs it for ACME HTTP-01"
  fi
fi

USED_TCP=""; USED_UDP=""
reserve_tcp() { USED_TCP+=" $1 "; }
reserve_udp() { USED_UDP+=" $1 "; }
reserved_tcp() { [[ "$USED_TCP" == *" $1 "* ]]; }
reserved_udp() { [[ "$USED_UDP" == *" $1 "* ]]; }

choose_tcp_port() {
  local preferred="$1" label="$2" explicit="$3" candidate
  if ! reserved_tcp "$preferred" && ! port_in_use "$preferred" tcp; then
    reserve_tcp "$preferred"; printf '%s' "$preferred"; return
  fi
  if [[ "$explicit" -eq 1 ]]; then
    warn "port ${preferred}/tcp for ${label} is busy:"
    port_owner "$preferred" >&2 || true
    die "choose another ${label} port explicitly"
  fi
  candidate=$((preferred + 1))
  while (( candidate <= 65535 )); do
    if (( candidate >= 1024 )) && ! reserved_tcp "$candidate" && ! port_in_use "$candidate" tcp; then
      warn "${label}: ${preferred}/tcp busy, auto-selected ${candidate}/tcp"
      reserve_tcp "$candidate"; printf '%s' "$candidate"; return
    fi
    candidate=$((candidate + 1))
  done
  die "no free TCP port found for ${label}"
}

choose_udp_port() {
  local preferred="$1" label="$2" explicit="$3" candidate
  if ! reserved_udp "$preferred" && ! port_in_use "$preferred" udp; then
    reserve_udp "$preferred"; printf '%s' "$preferred"; return
  fi
  if [[ "$explicit" -eq 1 ]]; then
    warn "port ${preferred}/udp for ${label} is busy:"
    port_owner "$preferred" >&2 || true
    die "choose another ${label} port explicitly"
  fi
  candidate=$((preferred + 1))
  while (( candidate <= 65535 )); do
    if (( candidate >= 1024 )) && ! reserved_udp "$candidate" && ! port_in_use "$candidate" udp; then
      warn "${label}: ${preferred}/udp busy, auto-selected ${candidate}/udp"
      reserve_udp "$candidate"; printf '%s' "$candidate"; return
    fi
    candidate=$((candidate + 1))
  done
  die "no free UDP port found for ${label}"
}

# Shadowsocks binds the same port on TCP and UDP, so both must be free.
choose_ss_port() {
  local preferred="$1" explicit="$2" candidate
  if ! reserved_tcp "$preferred" && ! reserved_udp "$preferred" \
    && ! port_in_use "$preferred" tcp && ! port_in_use "$preferred" udp; then
    reserve_tcp "$preferred"; reserve_udp "$preferred"
    printf '%s' "$preferred"; return
  fi
  if [[ "$explicit" -eq 1 ]]; then
    warn "port ${preferred}/tcp+udp for Shadowsocks is busy:"
    port_owner "$preferred" >&2 || true
    die "choose another Shadowsocks port explicitly"
  fi
  candidate=$((preferred + 1))
  while (( candidate <= 65535 )); do
    if (( candidate >= 1024 )) && ! reserved_tcp "$candidate" && ! reserved_udp "$candidate" \
      && ! port_in_use "$candidate" tcp && ! port_in_use "$candidate" udp; then
      warn "Shadowsocks: ${preferred}/tcp+udp busy, auto-selected ${candidate}"
      reserve_tcp "$candidate"; reserve_udp "$candidate"
      printf '%s' "$candidate"; return
    fi
    candidate=$((candidate + 1))
  done
  die "no free TCP+UDP port found for Shadowsocks"
}

PANEL_PORT="$(choose_tcp_port "$PANEL_PORT" "panel" "$PANEL_PORT_EXPLICIT")"
# Hysteria2 must not reuse the panel/SS port (edge.py enforces this).
reserve_udp "$PANEL_PORT"
VLESS_PORT="$(choose_tcp_port "$VLESS_PORT" "VLESS" "$VLESS_PORT_EXPLICIT")"
SS_PORT="$(choose_ss_port "$SS_PORT" "$SS_PORT_EXPLICIT")"
HY2_PORT="$(choose_udp_port "$HY2_PORT" "Hysteria2" "$HY2_PORT_EXPLICIT")"
# Caddy's ACME listener must not reuse the Hysteria2 UDP port either.
reserve_tcp "$HY2_PORT"

# Caddy's ACME HTTP listener.
if [[ -n "$DOMAIN" ]]; then
  if [[ $NGINX_FORWARD -eq 1 ]]; then
    preferred="${CADDY_HTTP_PORT:-8080}"
    [[ "$preferred" == "80" ]] && preferred=8080
    CADDY_HTTP_PORT="$(choose_tcp_port "$preferred" "Caddy ACME" 0)"
  else
    CADDY_HTTP_PORT="${CADDY_HTTP_PORT:-80}"
    if [[ "$CADDY_HTTP_PORT" != "80" ]]; then
      warn "Caddy ACME is set to ${CADDY_HTTP_PORT}/tcp; HTTP-01 still needs public port 80 (proxy it to this port)"
    fi
    reserve_tcp "$CADDY_HTTP_PORT"
  fi
else
  CADDY_HTTP_PORT=""
fi

# ------------------------------------------------------------------ DNS checks
if [[ -n "$DOMAIN" && $OPT_SKIP_DNS_CHECK -eq 0 ]]; then
  dns_ok=1
  if command -v getent >/dev/null 2>&1; then
    dns_ips="$(getent ahostsv4 "$DOMAIN" 2>/dev/null | awk '{print $1}' | sort -u | tr '\n' ' ' || true)"
    if [[ -z "$dns_ips" ]]; then
      dns_ok=0
    elif [[ " $dns_ips " != *" $PUBLIC_IP "* ]]; then
      dns_ok=0
    fi
  fi
  if [[ $dns_ok -eq 0 ]]; then
    warn "$DOMAIN does not resolve to $PUBLIC_IP yet; ACME HTTP-01 will fail"
    warn "create/fix the A record, or rerun with --skip-dns-check"
  fi
fi

# --------------------------------------------------------------- nginx handling
NGINX_CONF_PATH=""
NGINX_INCLUDE_READY=0
if [[ $NGINX_FORWARD -eq 1 ]]; then
  [[ $nginx_present -eq 1 ]] || die "Nginx forwarding requested but Nginx is not active"
  if grep -R -q --exclude='edge-stack-acme.conf' --exclude='*.bak*' \
      'edge-stack-acme' /etc/nginx 2>/dev/null; then
    NGINX_INCLUDE_READY=1
  fi
fi

write_nginx_snippet() {
  mkdir -p "$(dirname "$NGINX_SNIPPET")"
  if [[ -f "$NGINX_SNIPPET" ]]; then
    cp -a "$NGINX_SNIPPET" "${NGINX_SNIPPET}.bak.$(date +%Y%m%d-%H%M%S)"
  fi
  cat >"$NGINX_SNIPPET" <<EOF
# Managed by EdgeStack deploy.sh
# Include this file inside the server { } block for ${DOMAIN}.
location ^~ /.well-known/acme-challenge/ {
    proxy_pass http://127.0.0.1:${CADDY_HTTP_PORT};
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
}
EOF
  chmod 644 "$NGINX_SNIPPET"
}

write_nginx_dedicated() {
  local target="$1"
  mkdir -p "$(dirname "$target")"
  if [[ -f "$target" ]]; then
    cp -a "$target" "${target}.bak.$(date +%Y%m%d-%H%M%S)"
  fi
  cat >"$target" <<EOF
# Managed by EdgeStack deploy.sh
server {
    listen 80;
    server_name ${DOMAIN};

    include ${NGINX_SNIPPET};

    location / {
        return 301 https://\$host:${PANEL_PORT}\$request_uri;
    }
}
EOF
  chmod 644 "$target"
}

nginx_test_reload() {
  nginx -t
  if systemctl is-active --quiet nginx 2>/dev/null; then
    systemctl reload nginx
  else
    nginx -s reload
  fi
}

if [[ $NGINX_FORWARD -eq 1 ]]; then
  write_nginx_snippet
  if [[ $NGINX_INCLUDE_READY -eq 0 ]]; then
    existing_domain=0
    if grep -R -q -E --exclude='edge-stack-acme.conf' --exclude='*.bak*' \
        "server_name[^;]*([[:space:]]|^)${DOMAIN//./\\.}([[:space:];]|$)" /etc/nginx 2>/dev/null; then
      existing_domain=1
    fi
    if [[ $existing_domain -eq 1 && $OPT_NGINX_FORCE -eq 0 ]]; then
      warn "Nginx already has a server block for ${DOMAIN}."
      warn "Add this line inside that server block, then rerun deploy.sh:"
      warn "    include ${NGINX_SNIPPET};"
      warn "Or rerun with --nginx-force to create a dedicated :80 block."
      die "Nginx domain conflict; no files were changed except the snippet"
    fi
    NGINX_CONF_PATH="$NGINX_DEDICATED"
  fi
fi

# ------------------------------------------------------------------ write .env
env_quote() {
  local value="$1"
  if [[ "$value" =~ ^[A-Za-z0-9_./:@+,=-]*$ ]]; then
    printf '%s' "$value"
    return
  fi
  # Backticks are literal inside single quotes for both `source` and Docker
  # Compose's env_file parser; double quotes would make `source` run them.
  if [[ "$value" == *'`'* ]]; then
    if [[ "$value" == *"'"* ]]; then
      printf '[deploy] ERROR: a value cannot contain both a backtick and a single quote\n' >&2
      return 1
    fi
    printf "'%s'" "$value"
    return
  fi
  value="${value//\\/\\\\}"
  value="${value//\"/\\\"}"
  value="${value//\$/\\\$}"
  printf '"%s"' "$value"
}

write_env() {
  local tmp
  tmp="$(mktemp "$ROOT/.env.tmp.XXXXXX")"
  chmod 600 "$tmp"
  {
    cat <<EOF
# Generated by EdgeStack deploy.sh on $(date -u '+%Y-%m-%dT%H:%M:%SZ')
# Contains live credentials. Keep this file private; it is gitignored.
COMPOSE_PROJECT_NAME=$(env_quote "${COMPOSE_PROJECT_NAME:-edge-stack}")
EDGE_IMAGE=$(env_quote "$IMAGE")
TZ=$(env_quote "$TZ_VALUE")

EDGE_DOMAIN=$(env_quote "$DOMAIN")
EDGE_ACME_EMAIL=$(env_quote "$ACME_EMAIL")
EDGE_PUBLIC_IP=$(env_quote "$PUBLIC_IP")

EDGE_PANEL_PORT=$(env_quote "$PANEL_PORT")
EDGE_PANEL_USER=$(env_quote "$PANEL_USER")
EDGE_PANEL_PASSWORD=$(env_quote "$PANEL_PASSWORD")

EDGE_VLESS_PORT=$(env_quote "$VLESS_PORT")
EDGE_SS_PORT=$(env_quote "$SS_PORT")
EDGE_HY2_PORT=$(env_quote "$HY2_PORT")

EDGE_SNI=$(env_quote "$SNI")
EDGE_REALITY_DEST=$(env_quote "$DEST")
EDGE_UUID=$(env_quote "$UUID_VALUE")
EDGE_REALITY_PRIVATE=$(env_quote "$REALITY_PRIVATE_VALUE")
EDGE_REALITY_PUBLIC=$(env_quote "$REALITY_PUBLIC_VALUE")
EDGE_SHORT_ID=$(env_quote "$SHORT_ID_VALUE")

EDGE_HY2_SNI=$(env_quote "${EDGE_HY2_SNI:-}")
EDGE_MASQUERADE_URL=$(env_quote "${EDGE_MASQUERADE_URL:-}")
EDGE_SS_PASSWORD=$(env_quote "$SS_PASSWORD_VALUE")
EDGE_HY2_PASSWORD=$(env_quote "$HY2_PASSWORD_VALUE")
EDGE_HY2_OBFS_PASSWORD=$(env_quote "$HY2_OBFS_VALUE")
EDGE_SUB_TOKEN=$(env_quote "$SUB_TOKEN_VALUE")

EDGE_NGINX_FORWARD=$([[ $NGINX_FORWARD -eq 1 ]] && echo 1 || echo 0)
EDGE_CADDY_HTTP_PORT=$(env_quote "${CADDY_HTTP_PORT:-80}")
EDGE_NGINX_CONF=$(env_quote "$NGINX_CONF_PATH")
EDGE_NGINX_SNIPPET=$(env_quote "$NGINX_SNIPPET")
EDGE_ACME_CA=$(env_quote "$ACME_CA")

EDGE_BRAND=$(env_quote "$BRAND")
EDGE_LOCATION=$(env_quote "$LOCATION")
EDGE_NODE_PREFIX=$(env_quote "$PREFIX")
EDGE_LOG_LEVEL=$(env_quote "${EDGE_LOG_LEVEL:-warning}")

EDGE_ENABLE_HARDENING=$(env_quote "$HARDENING")
EDGE_SWAP_SIZE=$(env_quote "$SWAP_SIZE")
EDGE_SSH_DISABLE_PASSWORD=$(env_quote "$SSH_DISABLE_PASSWORD")
EOF
  } >"$tmp"
  chmod 600 "$tmp"
  mv -f "$tmp" "$ENV_FILE"
}

panel_url() {
  if [[ -n "$DOMAIN" ]]; then
    printf 'https://%s:%s/' "$DOMAIN" "$PANEL_PORT"
  else
    printf 'http://%s:%s/' "$PUBLIC_IP" "$PANEL_PORT"
  fi
}

if [[ $OPT_DRY_RUN -eq 1 ]]; then
  cat <<EOF
${C_BOLD}EdgeStack resolved plan${C_RESET}
  mode:              $([[ -n "$DOMAIN" ]] && echo domain || echo ip)
  domain:            ${DOMAIN:-<none>}
  public IP:         $PUBLIC_IP
  panel:             $(panel_url)
  panel user:        $PANEL_USER
  panel password:    $PANEL_PASSWORD
  VLESS REALITY:     ${PUBLIC_IP}:${VLESS_PORT}/tcp
  Shadowsocks 2022:  ${PUBLIC_IP}:${SS_PORT}/tcp+udp
  Hysteria2:         ${PUBLIC_IP}:${HY2_PORT}/udp
  Caddy ACME HTTP:   ${CADDY_HTTP_PORT:-n/a}
  host Nginx:        $([[ $NGINX_FORWARD -eq 1 ]] && echo forward || echo no)
  hardening:         $HARDENING
  image:             $IMAGE
  SNI / dest:        $SNI -> $DEST
EOF
  exit 0
fi

write_env

# Persist the generated secrets in .env before the container starts. REALITY
# keys stay empty and are generated by the container's pinned Xray binary.
ok "wrote $ENV_FILE (mode 0600)"

# The panel, links, QR images, subscriptions, certificates and secrets all live
# under ./data. Keep the tree root-only; Caddy inside the container runs as root.
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"

# -------------------------------------------------------------- host hardening
if [[ "$HARDENING" == "1" ]]; then
  log "applying idempotent host hardening (BBR, sysctl, swap, firewall, fail2ban, SSH)"
  if ! bash "$ROOT/scripts/harden.sh" --enable; then
    warn "host hardening reported an issue; continuing with container deployment"
  fi
else
  log "opening the required firewall ports only"
  bash "$ROOT/scripts/harden.sh" --firewall-only || warn "firewall update failed"
fi

# ---------------------------------------------------------------- nginx reload
if [[ $NGINX_FORWARD -eq 1 ]]; then
  if [[ -n "$NGINX_CONF_PATH" ]]; then
    write_nginx_dedicated "$NGINX_CONF_PATH"
  fi
  nginx_test_reload || die "nginx -t failed; check /etc/nginx and the EdgeStack snippet"
  ok "Nginx is forwarding ACME HTTP-01 to 127.0.0.1:${CADDY_HTTP_PORT}"
fi

# ------------------------------------------------------------------ docker run
[[ ${#COMPOSE[@]} -gt 0 ]] || die "Docker Compose is not available"
"${COMPOSE[@]}" config --quiet

if [[ $OPT_NO_BUILD -eq 1 ]]; then
  if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
    log "pulling image $IMAGE"
    "${COMPOSE[@]}" pull
  fi
  "${COMPOSE[@]}" up -d --remove-orphans
else
  log "building the multi-service image (first build downloads pinned binaries)"
  "${COMPOSE[@]}" build --pull
  "${COMPOSE[@]}" up -d --remove-orphans
fi

ok "container started; waiting for health"
health="unknown"
for _ in $(seq 1 90); do
  health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' edge-stack 2>/dev/null || echo missing)"
  case "$health" in
    healthy) break ;;
    unhealthy) break ;;
    exited|dead) break ;;
  esac
  sleep 2
done

if [[ "$health" != "healthy" ]]; then
  warn "health is currently: $health"
  if [[ -n "$DOMAIN" ]]; then
    warn "in domain mode this can mean ACME is still waiting for DNS/port 80; check:"
  else
    warn "container is not healthy; recent logs:"
  fi
  "${COMPOSE[@]}" logs --tail=80 edge-stack || true
  if [[ -z "$DOMAIN" ]]; then
    die "EdgeStack did not become healthy"
  fi
fi

cat <<EOF

${C_BOLD}${C_GREEN}EdgeStack is deployed${C_RESET}

  Panel:      ${C_CYAN}$(panel_url)${C_RESET}
  Username:   ${PANEL_USER}
  Password:   ${PANEL_PASSWORD}
  Config:     ${ENV_FILE}
  Data:       ${DATA_DIR}

  VLESS:      ${PUBLIC_IP}:${VLESS_PORT}/tcp   (REALITY, SNI ${SNI})
  SS2022:     ${PUBLIC_IP}:${SS_PORT}/tcp+udp
  Hysteria2:  ${PUBLIC_IP}:${HY2_PORT}/udp

  Links / QR: $(IFS=' '; printf '%s' "${COMPOSE[*]}") exec edge-stack edge links
  Status:     $(IFS=' '; printf '%s' "${COMPOSE[*]}") exec edge-stack edge status
  Logs:       $(IFS=' '; printf '%s' "${COMPOSE[*]}") logs -f --tail=100 edge-stack
  Backup:     sudo ./scripts/backup.sh

EOF

if [[ "$health" == "healthy" ]]; then
  "${COMPOSE[@]}" exec -T edge-stack edge links 2>/dev/null || true
else
  warn "panel/subscription links will be available after Caddy finishes ACME"
  warn "run: ${COMPOSE[*]} logs -f edge-stack"
fi

if [[ -n "$DOMAIN" && $NGINX_FORWARD -eq 1 ]]; then
  cat <<EOF

${C_YELLOW}Host Nginx:${C_RESET} ACME forwarding is active on port 80 for ${DOMAIN}.
  The panel itself is Caddy HTTPS on port ${PANEL_PORT}. If another site uses
  ${DOMAIN}, review ${NGINX_CONF_PATH:-$NGINX_SNIPPET}.
EOF
fi
