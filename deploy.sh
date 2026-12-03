#!/usr/bin/env bash
# EdgeStack one-click host deployment.
#
# The script checks the advertised address and listener ports before making
# changes. Host tuning and firewall updates are separate, explicit opt-ins.
set -Eeuo pipefail
IFS=$'\n\t'

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$ROOT"
umask 077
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
  --domain DOMAIN          Advertise this DNS name instead of the public IPv4
  --ip IP                  Advertise this IPv4 (use for NAT or multiple addresses)
  --panel-access MODE      private (default), direct with --panel-allow, or legacy
  --panel-allow IP/CIDR    trusted management sources, comma-separated
  --panel-port PORT        Panel TCP port (private: 2087; HTTPS domain: 443)
  --subscription-port PORT Separate public HTTPS subscription; requires --domain
                           and a private panel. Set 0 to disable it.
  --protocols LIST         vless,ss2022,hysteria2,singbox (comma-separated), or all
                           (default for new installs: vless)
  --email EMAIL            ACME email (only used with a public TLS endpoint)
  --vless-port PORT        VLESS REALITY TCP port (default 443)
  --ss-port PORT           Shadowsocks 2022 TCP+UDP port (domain 9443, IP 8443)
  --hy2-port PORT          Hysteria2 UDP port (default 443)
  --caddy-port PORT        Caddy ACME HTTP port (domain 80, or 8080 behind Nginx)
  --panel-user USER        Legacy Basic Auth only; new admins are set on first login
  --panel-password PASS    Legacy Basic Auth only
  --sni HOST               REALITY camouflage SNI (default www.quadranet.com)
  --dest HOST:PORT         REALITY destination (default: the chosen SNI on port 443)
  --node-prefix NAME       Node name prefix (default EDGE)
  --location TEXT          Panel location label (default SELF-HOSTED)
  --brand NAME             Panel brand (default EDGE)

Host Nginx:
  --nginx auto|yes|no      auto: use forwarding only when Nginx owns port 80
  --nginx-force            Deprecated; existing server blocks are never replaced

Behaviour:
  --non-interactive        Never prompt; use flags, .env and safe defaults
  --reconfigure            Prompt again using the current .env as defaults
  --hardening              Opt in to host tuning and SSH/fail2ban hardening
  --no-hardening           Skip host tuning (default)
  --firewall               Opt in to active UFW/firewalld and managed node rules
  --no-firewall            Leave the firewall untouched (default)
  --install-docker         Opt in to Docker installation via apt/apk; on Oracle
                           Linux enable Docker's RHEL repository first
  --image IMAGE            Image to use with --no-build (or tag for local build)
  --no-build               Do not build; pull/use a compatible EDGE_IMAGE
  --staging                Use Let's Encrypt staging ACME directory
  --dry-run                Print the resolved plan without changing anything
  --skip-dns-check         Skip verifying the DNS A record
  --help                   Show this help

Examples:
  sudo ./deploy.sh
  sudo ./deploy.sh --non-interactive --ip 203.0.113.10
  sudo ./deploy.sh --non-interactive --domain edge.example.com
  sudo ./deploy.sh --non-interactive --domain edge.example.com \
       --subscription-port 8443 --email admin@example.com
EOF
}

# ------------------------------------------------------------------ arguments
OPT_DOMAIN=""; OPT_DOMAIN_SET=0
OPT_EMAIL=""; OPT_EMAIL_SET=0
OPT_IP=""; OPT_IP_SET=0
OPT_PANEL_PORT=""; OPT_PANEL_PORT_SET=0
OPT_PANEL_ACCESS=""; OPT_PANEL_ACCESS_SET=0
OPT_PANEL_ALLOW=""; OPT_PANEL_ALLOW_SET=0
OPT_SUB_PORT=""; OPT_SUB_PORT_SET=0
OPT_PROTOCOLS=""; OPT_PROTOCOLS_SET=0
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
OPT_HARDENING=0
OPT_FIREWALL=0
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
    --domain|--email|--ip|--panel-port|--panel-access|--panel-allow|--subscription-port|--protocols|--vless-port|--ss-port|--hy2-port|--caddy-port|--panel-user|--panel-password|--sni|--dest|--node-prefix|--location|--brand|--nginx|--image|--acme-ca)
      [[ $# -ge 2 && "$2" != --* ]] || die "$1 requires a value" ;;
  esac
  case "$1" in
    --domain) OPT_DOMAIN="${2:-}"; OPT_DOMAIN_SET=1; shift 2 ;;
    --domain=*) OPT_DOMAIN="${1#*=}"; OPT_DOMAIN_SET=1; shift ;;
    --email) OPT_EMAIL="${2:-}"; OPT_EMAIL_SET=1; shift 2 ;;
    --email=*) OPT_EMAIL="${1#*=}"; OPT_EMAIL_SET=1; shift ;;
    --ip) OPT_IP="${2:-}"; OPT_IP_SET=1; shift 2 ;;
    --ip=*) OPT_IP="${1#*=}"; OPT_IP_SET=1; shift ;;
    --panel-port) OPT_PANEL_PORT="${2:-}"; OPT_PANEL_PORT_SET=1; shift 2 ;;
    --panel-port=*) OPT_PANEL_PORT="${1#*=}"; OPT_PANEL_PORT_SET=1; shift ;;
    --panel-access) OPT_PANEL_ACCESS="${2:-}"; OPT_PANEL_ACCESS_SET=1; shift 2 ;;
    --panel-access=*) OPT_PANEL_ACCESS="${1#*=}"; OPT_PANEL_ACCESS_SET=1; shift ;;
    --panel-allow) OPT_PANEL_ALLOW="$2"; OPT_PANEL_ALLOW_SET=1; shift 2 ;;
    --panel-allow=*) OPT_PANEL_ALLOW="${1#*=}"; OPT_PANEL_ALLOW_SET=1; shift ;;
    --subscription-port) OPT_SUB_PORT="${2:-}"; OPT_SUB_PORT_SET=1; shift 2 ;;
    --subscription-port=*) OPT_SUB_PORT="${1#*=}"; OPT_SUB_PORT_SET=1; shift ;;
    --protocols) OPT_PROTOCOLS="$2"; OPT_PROTOCOLS_SET=1; shift 2 ;;
    --protocols=*) OPT_PROTOCOLS="${1#*=}"; OPT_PROTOCOLS_SET=1; shift ;;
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
    --firewall) OPT_FIREWALL=1; shift ;;
    --no-firewall) OPT_FIREWALL=0; shift ;;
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

if [[ $OPT_DRY_RUN -eq 0 ]]; then
  [[ "$(uname -s)" == Linux ]] || die "deploy on the Linux VPS, not a local desktop"
  [[ $EUID -eq 0 ]] || die "run as root: sudo ./deploy.sh"
fi
command -v python3 >/dev/null 2>&1 || die "install Python 3 before running the deployer"
command -v ss >/dev/null 2>&1 || die "install iproute2 (ss) for listener preflight"

# Use only a trusted local .env: it is also read by the legacy ops scripts.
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
EGRESS_IPV4="${EDGE_EGRESS_IPV4:-}"
PANEL_PORT="${EDGE_PANEL_PORT:-}"
SUB_PORT="${EDGE_SUBSCRIPTION_PORT:-0}"
VLESS_PORT="${EDGE_VLESS_PORT:-}"
SS_PORT="${EDGE_SS_PORT:-}"
HY2_PORT="${EDGE_HY2_PORT:-}"
CADDY_HTTP_PORT="${EDGE_CADDY_HTTP_PORT:-}"
PANEL_USER="${EDGE_PANEL_USER:-admin}"
PANEL_PASSWORD="${EDGE_PANEL_PASSWORD:-}"
SNI="${EDGE_SNI:-www.quadranet.com}"
DEST="${EDGE_REALITY_DEST:-}"  # Empty follows EDGE_SNI in the runtime renderer.
PREFIX="${EDGE_NODE_PREFIX:-EDGE}"
LOCATION="${EDGE_LOCATION:-SELF-HOSTED}"
BRAND="${EDGE_BRAND:-EDGE}"
IMAGE="${EDGE_IMAGE:-edge-stack:local}"
ACME_CA="${EDGE_ACME_CA:-}"
TZ_VALUE="${TZ:-UTC}"
SSH_DISABLE_PASSWORD="${EDGE_SSH_DISABLE_PASSWORD:-0}"
SWAP_SIZE="${EDGE_SWAP_SIZE:-2G}"

if [[ $OPT_PANEL_ACCESS_SET -eq 1 ]]; then
  PANEL_ACCESS="$OPT_PANEL_ACCESS"
else
  PANEL_ACCESS="$(EDGE_DATA_DIR="$DATA_DIR" python3 \
    "$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py" panel-access)"
fi
[[ "$PANEL_ACCESS" == private || "$PANEL_ACCESS" == direct || "$PANEL_ACCESS" == legacy ]] || die "--panel-access must be private, direct or legacy"
PANEL_ALLOW="${EDGE_PANEL_ALLOW:-}"
[[ $OPT_PANEL_ALLOW_SET -eq 0 ]] || PANEL_ALLOW="$OPT_PANEL_ALLOW"
if [[ "$PANEL_ACCESS" == direct ]]; then
  python3 - "$PANEL_ALLOW" <<'PY' || die "direct panel access requires trusted --panel-allow IPs or CIDRs"
import ipaddress, sys
values = [v.strip() for v in sys.argv[1].split(",") if v.strip()]
try:
    assert values and all(ipaddress.ip_network(v, strict=False).prefixlen for v in values)
except (ValueError, AssertionError):
    raise SystemExit(1)
PY
fi

# A hand-written .env can omit the launch ports. Keep saved values on redeploy.
if [[ -f "$DATA_DIR/runtime.json" ]]; then
  previous_ports="$(python3 - "$DATA_DIR/runtime.json" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    saved = json.load(stream)
print(saved.get("panel_port", ""), saved.get("vless_port", ""), sep=":")
PY
)"
  IFS=: read -r previous_panel previous_vless <<<"$previous_ports"
  PANEL_PORT="${PANEL_PORT:-$previous_panel}"
  VLESS_PORT="${VLESS_PORT:-$previous_vless}"
fi
PANEL_PORT_EXPLICIT=0; [[ -n "$PANEL_PORT" ]] && PANEL_PORT_EXPLICIT=1
VLESS_PORT_EXPLICIT=0; [[ -n "$VLESS_PORT" ]] && VLESS_PORT_EXPLICIT=1
SS_PORT_EXPLICIT=0; [[ -n "${EDGE_SS_PORT:-}" ]] && SS_PORT_EXPLICIT=1
HY2_PORT_EXPLICIT=0; [[ -n "${EDGE_HY2_PORT:-}" ]] && HY2_PORT_EXPLICIT=1
CADDY_PORT_EXPLICIT=0; [[ -n "$CADDY_HTTP_PORT" && "$CADDY_HTTP_PORT" != 80 ]] && CADDY_PORT_EXPLICIT=1

[[ $OPT_DOMAIN_SET -eq 1 ]] && { DOMAIN="$OPT_DOMAIN"; }
[[ $OPT_EMAIL_SET -eq 1 ]] && ACME_EMAIL="$OPT_EMAIL"
[[ $OPT_IP_SET -eq 1 ]] && PUBLIC_IP="$OPT_IP"
[[ $OPT_PANEL_PORT_SET -eq 1 ]] && { PANEL_PORT="$OPT_PANEL_PORT"; PANEL_PORT_EXPLICIT=1; }
[[ $OPT_SUB_PORT_SET -eq 1 ]] && SUB_PORT="$OPT_SUB_PORT"
[[ $OPT_VLESS_PORT_SET -eq 1 ]] && { VLESS_PORT="$OPT_VLESS_PORT"; VLESS_PORT_EXPLICIT=1; }
[[ $OPT_SS_PORT_SET -eq 1 ]] && { SS_PORT="$OPT_SS_PORT"; SS_PORT_EXPLICIT=1; }
[[ $OPT_HY2_PORT_SET -eq 1 ]] && { HY2_PORT="$OPT_HY2_PORT"; HY2_PORT_EXPLICIT=1; }
[[ $OPT_CADDY_PORT_SET -eq 1 ]] && { CADDY_HTTP_PORT="$OPT_CADDY_PORT"; CADDY_PORT_EXPLICIT=1; }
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
    printf 'Node domain (blank keeps the default, - selects IP) [%s]: ' "$DOMAIN"
    read -r answer
    DOMAIN="${answer:-$DOMAIN}"
    if [[ "$DOMAIN" == - ]]; then DOMAIN=""; fi
  fi
  if [[ -n "$DOMAIN" && "$PANEL_ACCESS" == private && $OPT_SUB_PORT_SET -eq 0 ]]; then
    printf 'Public HTTPS subscription port (0 disables it) [%s]: ' "$SUB_PORT"
    read -r answer
    SUB_PORT="${answer:-$SUB_PORT}"
  fi
  if [[ -n "$DOMAIN" && ( "$PANEL_ACCESS" != private || "$SUB_PORT" != 0 ) && $OPT_EMAIL_SET -eq 0 ]]; then
    printf 'ACME email (optional) [%s]: ' "$ACME_EMAIL"
    read -r answer
    ACME_EMAIL="${answer:-$ACME_EMAIL}"
  fi
fi

DOMAIN="$(printf '%s' "${DOMAIN%.}" | tr '[:upper:]' '[:lower:]')"
if [[ -n "$DOMAIN" ]]; then
  [[ ${#DOMAIN} -le 253 && "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$ ]] \
    || die "invalid domain: $DOMAIN"
  [[ -z "$ACME_EMAIL" || "$ACME_EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] \
    || die "invalid ACME email: $ACME_EMAIL"
fi

# Recompute mode-dependent defaults only when the user has not pinned a port.
if [[ $PANEL_PORT_EXPLICIT -eq 0 ]]; then
  if [[ -n "$DOMAIN" && "$PANEL_ACCESS" == direct ]]; then PANEL_PORT=443
  elif [[ -n "$DOMAIN" && "$PANEL_ACCESS" == legacy ]]; then PANEL_PORT=8443
  else PANEL_PORT=2087; fi
fi
# Do not silently choose a different HTTPS panel port. If 443 belongs to a
# live service, retain its listener and ask the operator to choose a frontend.
if [[ -n "$DOMAIN" && "$PANEL_ACCESS" == direct && "$PANEL_PORT" == 443 ]]; then PANEL_PORT_EXPLICIT=1; fi
if [[ $SS_PORT_EXPLICIT -eq 0 ]]; then
  if [[ -n "$DOMAIN" ]]; then SS_PORT=9443; else SS_PORT=8443; fi
fi
if [[ $VLESS_PORT_EXPLICIT -eq 0 ]]; then
  if [[ "$PANEL_PORT" == 443 && -n "$DOMAIN" && "$PANEL_ACCESS" == direct && ! -f "$DATA_DIR/runtime.json" ]]; then
    VLESS_PORT=2443
  else
    VLESS_PORT=443
  fi
fi
if [[ $HY2_PORT_EXPLICIT -eq 0 ]]; then HY2_PORT=443; fi

prompt_port() {
  local target="$1" explicit="$2" label="$3" answer
  printf '%s [%s]: ' "$label" "${!target}"
  read -r answer
  if [[ -n "$answer" ]]; then
    printf -v "$target" '%s' "$answer"
    printf -v "$explicit" '%s' 1
  fi
}

resolve_protocols() {
  EDGE_DATA_DIR="$DATA_DIR" EDGE_PROTOCOLS="$1" python3 \
    "$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py" protocols
}
if [[ $OPT_PROTOCOLS_SET -eq 1 && -z "$OPT_PROTOCOLS" ]]; then die "--protocols needs a non-empty selection"; fi
PROTOCOLS="$(resolve_protocols "${OPT_PROTOCOLS:-${EDGE_PROTOCOLS:-}}")"
if [[ $INTERACTIVE -eq 1 && $ASK_CONFIG -eq 1 && $OPT_PROTOCOLS_SET -eq 0 ]]; then
  printf 'Protocols (vless,ss2022,hysteria2,singbox or all) [%s]: ' "$PROTOCOLS"
  read -r answer
  if [[ -n "$answer" ]]; then PROTOCOLS="$(resolve_protocols "$answer")"; fi
fi

has_protocol() { [[ ",$PROTOCOLS," == *",$1,"* ]]; }

if [[ $INTERACTIVE -eq 1 && $ASK_CONFIG -eq 1 ]]; then
  if [[ $OPT_PANEL_PORT_SET -eq 0 ]]; then prompt_port PANEL_PORT PANEL_PORT_EXPLICIT 'Panel TCP port'; fi
  if has_protocol vless && [[ $OPT_VLESS_PORT_SET -eq 0 ]]; then prompt_port VLESS_PORT VLESS_PORT_EXPLICIT 'VLESS REALITY TCP port'; fi
  if has_protocol ss2022 && [[ $OPT_SS_PORT_SET -eq 0 ]]; then prompt_port SS_PORT SS_PORT_EXPLICIT 'Shadowsocks TCP+UDP port'; fi
  if has_protocol hysteria2 && [[ $OPT_HY2_PORT_SET -eq 0 ]]; then prompt_port HY2_PORT HY2_PORT_EXPLICIT 'Hysteria2 UDP port'; fi
  if [[ "$PANEL_ACCESS" == legacy && $OPT_PANEL_PASSWORD_SET -eq 0 && $OPT_DRY_RUN -eq 0 ]]; then
    printf 'Panel password (blank keeps the existing/generated password): '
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

if [[ -z "$PUBLIC_IP" ]]; then
  PUBLIC_IP="$(EDGE_PUBLIC_IP= python3 "$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py" detect-ip 2>/dev/null || true)"
fi
if [[ $INTERACTIVE -eq 1 && $ASK_CONFIG -eq 1 && $OPT_IP_SET -eq 0 ]]; then
  printf 'Public IPv4 address [%s]: ' "$PUBLIC_IP"
  read -r answer
  PUBLIC_IP="${answer:-$PUBLIC_IP}"
fi
[[ -n "$PUBLIC_IP" ]] || die "could not detect public IP; pass --ip"
if ! public_ipv4 "$PUBLIC_IP"; then
  die "invalid or non-public IPv4 address: $PUBLIC_IP (use --ip)"
fi

if [[ -n "$DOMAIN" && $OPT_SKIP_DNS_CHECK -eq 0 ]]; then
  python3 - "$DOMAIN" "$PUBLIC_IP" <<'PY' || die "DNS check failed; create the A record or rerun with --skip-dns-check"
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
fi

normalize_port() {
  local target="$1" label="$2" minimum="${3:-1}" value="${!1}"
  [[ "$value" =~ ^[0-9]{1,5}$ ]] || die "$label port must be a decimal number"
  value=$((10#$value))
  (( value >= minimum && value <= 65535 )) || die "$label port out of range"
  printf -v "$target" '%s' "$value"
}

[[ "$PANEL_USER" =~ ^[A-Za-z0-9_.@-]{1,64}$ ]] || die "invalid panel user"
normalize_port PANEL_PORT panel
normalize_port VLESS_PORT VLESS
normalize_port SS_PORT Shadowsocks
normalize_port HY2_PORT Hysteria2
normalize_port SUB_PORT subscription 0
if [[ $SUB_PORT != 0 && ( -z "$DOMAIN" || "$PANEL_ACCESS" != private ) ]]; then
  die "a separate public subscription requires --domain and a private panel"
fi
if [[ -n "$CADDY_HTTP_PORT" || $OPT_CADDY_PORT_SET -eq 1 ]]; then
  normalize_port CADDY_HTTP_PORT Caddy
fi

if [[ -n "$PANEL_PASSWORD" ]]; then
  [[ "$PANEL_PASSWORD" != *$'\n'* && "$PANEL_PASSWORD" != *$'\r'* ]] || die "panel password must not contain newlines"
fi

# ------------------------------------------------------------ docker detection
install_docker() {
  log "Docker is missing; attempting installation"
  if command -v apk >/dev/null 2>&1; then
    apk add --no-cache docker docker-cli-compose || die 'enable the Alpine community repository for Docker and Compose'
    rc-update add docker default
    rc-service docker start
  elif command -v apt-get >/dev/null 2>&1; then
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-v2 \
      || DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io docker-compose-plugin
    systemctl enable --now docker || service docker start
  elif command -v dnf >/dev/null 2>&1; then
    dnf -y install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin \
      || die "configure Docker's official RHEL repository first (see docs/docker-deploy.zh-CN.md)"
    systemctl enable --now docker
  fi
  if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
    die "install Docker Engine and Compose v2 from your distribution or Docker's package repository"
  fi
  docker info >/dev/null 2>&1 || die "Docker daemon is not running"
}

if [[ $OPT_DRY_RUN -eq 0 ]]; then
  if [[ $OPT_INSTALL_DOCKER -eq 1 ]] && ! docker compose version >/dev/null 2>&1; then
    install_docker
  fi
  command -v docker >/dev/null 2>&1 || die "Docker is missing; install it or explicitly use --install-docker"
  local_endpoint="${DOCKER_HOST:-}"
  if [[ -n "${DOCKER_CONTEXT:-}" || -z "$local_endpoint" ]]; then
    local_endpoint="$(docker context inspect --format '{{.Endpoints.docker.Host}}')"
  fi
  [[ "$local_endpoint" == unix://* ]] || die "use the VPS's local Unix-socket Docker daemon"
  if docker compose version >/dev/null 2>&1; then
    COMPOSE=(docker compose)
  elif command -v docker-compose >/dev/null 2>&1; then
    COMPOSE=(docker-compose)
  else
    die "Docker Compose v2 is not available"
  fi
  docker info >/dev/null 2>&1 || die "Docker daemon is not reachable"
fi

# Keep the old stack running during preflight and build. Only ignore sockets
# when Docker identifies the owners as part of this exact Compose project.
PORT_OWNED_PIDS=" "
if command -v docker >/dev/null 2>&1 && docker container inspect edge-stack >/dev/null 2>&1; then
  owner_format='{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
  working_dir="$(docker container inspect -f "$owner_format" edge-stack)"
  compose_project="$(docker container inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' edge-stack)"
  if [[ -d "$working_dir" && "$(cd "$working_dir" && pwd -P)" == "$ROOT" &&
        "$compose_project" == "${COMPOSE_PROJECT_NAME:-edge-stack}" ]]; then
    previous_pids="$(docker top edge-stack -eo pid 2>/dev/null | awk '$1 ~ /^[0-9]+$/ {printf "%s ", $1}' || true)"
    PORT_OWNED_PIDS+="$previous_pids"
  else
    die "another container named edge-stack belongs to a different project; leaving it untouched"
  fi
fi

# ------------------------------------------------------------------- port logic
# shellcheck source=scripts/deploy-ports.sh
source "$ROOT/scripts/deploy-ports.sh"
PORT_USED_TCP=""; PORT_USED_UDP=""
if [[ -f "$DATA_DIR/management.sqlite3" ]]; then
  managed_ports="$(EDGE_DATA_DIR="$DATA_DIR" EDGE_PROTOCOLS="$PROTOCOLS" \
    python3 "$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py" managed-ports)"
  while IFS=: read -r transport port; do
    case "$transport" in
      tcp) PORT_USED_TCP+=" $port " ;;
      udp) PORT_USED_UDP+=" $port " ;;
    esac
  done <<<"$managed_ports"
fi
PORT_LISTENERS="$(ss -H -lntup)" || die "could not inspect host TCP/UDP listeners"

ACME_ENABLED=0
NGINX_FORWARD=0
if [[ -n "$DOMAIN" && ( "$PANEL_ACCESS" != private || $SUB_PORT != 0 ) ]]; then
  ACME_ENABLED=1
  port_80_owners="$(port_rows 80 tcp)"
  case "$OPT_NGINX" in
    auto) if [[ "$port_80_owners" == *'"nginx"'* ]]; then NGINX_FORWARD=1; fi ;;
    yes) NGINX_FORWARD=1 ;;
    no) ;;
    *) die "--nginx must be auto, yes or no" ;;
  esac
  if [[ $NGINX_FORWARD -eq 1 ]]; then
    command -v nginx >/dev/null 2>&1 && pgrep -x nginx >/dev/null 2>&1 \
      || die "ACME forwarding requires an active host Nginx"
    if [[ $OPT_CADDY_PORT_SET -eq 1 && "$CADDY_HTTP_PORT" == 80 ]]; then
      die "the Caddy ACME backend must not share Nginx's TCP port 80"
    fi
    if [[ -z "$CADDY_HTTP_PORT" || "$CADDY_HTTP_PORT" == 80 ]]; then CADDY_HTTP_PORT=8080; fi
  else
    CADDY_HTTP_PORT="${CADDY_HTTP_PORT:-80}"
    CADDY_PORT_EXPLICIT=1
    if [[ "$CADDY_HTTP_PORT" != 80 ]]; then
      warn "HTTP-01 still needs public TCP 80 forwarded to $CADDY_HTTP_PORT"
    fi
  fi
else
  CADDY_HTTP_PORT=""
  if [[ "$PANEL_ACCESS" == legacy ]]; then warn "legacy IP panel uses public, unencrypted HTTP"; fi
fi

# Reserve all explicit ports first. This prevents an automatically moved port
# from taking one the operator explicitly requested for another service.
if [[ $ACME_ENABLED -eq 1 && $CADDY_PORT_EXPLICIT -eq 1 ]]; then
  assign_port CADDY_HTTP_PORT "$CADDY_HTTP_PORT" tcp 1 'Caddy ACME'
fi
if [[ $SUB_PORT != 0 ]]; then assign_port SUB_PORT "$SUB_PORT" tcp 1 'HTTPS subscription'; fi
if [[ $PANEL_PORT_EXPLICIT -eq 1 ]]; then assign_port PANEL_PORT "$PANEL_PORT" tcp 1 panel; fi
if has_protocol vless && [[ $VLESS_PORT_EXPLICIT -eq 1 ]]; then assign_port VLESS_PORT "$VLESS_PORT" tcp 1 VLESS; fi
if has_protocol ss2022 && [[ $SS_PORT_EXPLICIT -eq 1 ]]; then assign_port SS_PORT "$SS_PORT" tcp+udp 1 Shadowsocks; fi
if has_protocol hysteria2 && [[ $HY2_PORT_EXPLICIT -eq 1 ]]; then assign_port HY2_PORT "$HY2_PORT" udp 1 Hysteria2; fi
if [[ $PANEL_PORT_EXPLICIT -eq 0 ]]; then assign_port PANEL_PORT "$PANEL_PORT" tcp 0 panel; fi
if has_protocol vless && [[ $VLESS_PORT_EXPLICIT -eq 0 ]]; then assign_port VLESS_PORT "$VLESS_PORT" tcp 0 VLESS; fi
if has_protocol ss2022 && [[ $SS_PORT_EXPLICIT -eq 0 ]]; then assign_port SS_PORT "$SS_PORT" tcp+udp 0 Shadowsocks; fi
if has_protocol hysteria2 && [[ $HY2_PORT_EXPLICIT -eq 0 ]]; then assign_port HY2_PORT "$HY2_PORT" udp 0 Hysteria2; fi
if [[ $ACME_ENABLED -eq 1 && $CADDY_PORT_EXPLICIT -eq 0 ]]; then
  assign_port CADDY_HTTP_PORT "$CADDY_HTTP_PORT" tcp 0 'Caddy ACME'
fi

# --------------------------------------------------------------- nginx handling
NGINX_CONF_PATH=""
NGINX_NEEDS_INCLUDE=0
if [[ $NGINX_FORWARD -eq 1 ]]; then
  nginx_config="$(nginx -T 2>&1)" || die "could not read the active Nginx configuration; verify nginx -t with sudo"
  unmanaged_domain=0
  include_found=0
  while IFS= read -r domain_file; do
    if [[ "$domain_file" != "$NGINX_DEDICATED" ]]; then
      unmanaged_domain=1
      if grep -Fq "include $NGINX_SNIPPET;" "$domain_file"; then include_found=1; fi
    fi
  done < <(awk -v domain="$DOMAIN" '
    /^# configuration file / { path = $0; sub(/^# configuration file /, "", path); sub(/:$/, "", path); config = ""; next }
    { sub(/#.*/, ""); config = config " " $0; while (match(config, /;/)) {
      statement = substr(config, 1, RSTART - 1); config = substr(config, RSTART + 1)
      sub(/^.*[{}]/, "", statement); sub(/^[[:space:]]+/, "", statement)
      n = split(statement, words, /[[:space:]]+/)
      if (words[1] == "server_name") for (i = 2; i <= n; i++) if (words[i] == domain) { print path; break }
    } }
  ' <<<"$nginx_config")
  if [[ $unmanaged_domain == 1 ]]; then
    if [[ $OPT_NGINX_FORCE -eq 1 ]]; then warn "not creating a duplicate Nginx server block for $DOMAIN"; fi
    if [[ $include_found == 0 ]]; then NGINX_NEEDS_INCLUDE=1; fi
  else
    NGINX_CONF_PATH="$NGINX_DEDICATED"
  fi
fi

write_nginx_snippet() {
  mkdir -p "$(dirname "$NGINX_SNIPPET")"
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
  local target="$1" fallback='return 404;'
  if [[ "$PANEL_ACCESS" == legacy ]]; then
    fallback="return 301 https://\$host:${PANEL_PORT}\$request_uri;"
  fi
  mkdir -p "$(dirname "$target")"
  cat >"$target" <<EOF
# Managed by EdgeStack deploy.sh
server {
    listen 80;
    server_name ${DOMAIN};

    include ${NGINX_SNIPPET};

    location / {
        $fallback
    }
}
EOF
  chmod 644 "$target"
}

nginx_test_reload() {
  local active_config
  active_config="$(nginx -T 2>&1)" || return 1
  grep -Fxq "# configuration file $NGINX_SNIPPET:" <<<"$active_config" || return 1
  if [[ -n "$NGINX_CONF_PATH" ]]; then
    grep -Fxq "# configuration file $NGINX_CONF_PATH:" <<<"$active_config" || return 1
  fi
  if systemctl is-active --quiet nginx 2>/dev/null; then
    systemctl reload nginx
  else
    nginx -s reload
  fi
}

assert_managed_nginx_path() {
  local path="$1"
  if [[ -e "$path" || -L "$path" ]]; then
    [[ ! -L "$path" && -f "$path" ]] && grep -Fxq '# Managed by EdgeStack deploy.sh' "$path" \
      || die "refusing to overwrite unmanaged Nginx configuration: $path"
  fi
}

configure_nginx() (
  assert_managed_nginx_path "$NGINX_SNIPPET"
  if [[ -n "$NGINX_CONF_PATH" ]]; then assert_managed_nginx_path "$NGINX_CONF_PATH"; fi
  local backup committed=0
  backup="$(mktemp -d)"
  if [[ -f "$NGINX_SNIPPET" ]]; then cp -p "$NGINX_SNIPPET" "$backup/snippet"; fi
  if [[ -n "$NGINX_CONF_PATH" && -f "$NGINX_CONF_PATH" ]]; then cp -p "$NGINX_CONF_PATH" "$backup/server"; fi
  trap '
    if [[ $committed == 0 ]]; then
      if [[ -f "$backup/snippet" ]]; then cp -p "$backup/snippet" "$NGINX_SNIPPET"; else rm -f "$NGINX_SNIPPET"; fi
      if [[ -n "$NGINX_CONF_PATH" ]]; then
        if [[ -f "$backup/server" ]]; then cp -p "$backup/server" "$NGINX_CONF_PATH"; else rm -f "$NGINX_CONF_PATH"; fi
      fi
    fi
    rm -rf "$backup"
  ' EXIT

  write_nginx_snippet
  if [[ $NGINX_NEEDS_INCLUDE -eq 1 ]]; then
    committed=1
    warn "Nginx already has a server block for $DOMAIN. Add this inside its :80 server block, then rerun:"
    die "include $NGINX_SNIPPET;"
  fi
  if [[ -n "$NGINX_CONF_PATH" ]]; then write_nginx_dedicated "$NGINX_CONF_PATH"; fi
  nginx_test_reload || die "Nginx failed validation/reload or did not load the new files; restoring previous files"
  committed=1
)

# ------------------------------------------------------------------ write .env
# shellcheck source=scripts/deploy-env.sh
source "$ROOT/scripts/deploy-env.sh"
validate_env_overrides() {
  local value
  for value in "$PANEL_PASSWORD" "$PREFIX" "$LOCATION" "$BRAND" "$IMAGE" "$TZ_VALUE" \
    "$EGRESS_IPV4" "$ACME_CA" "$ACME_EMAIL" "$SNI" "$DEST" "$SWAP_SIZE" "$SSH_DISABLE_PASSWORD" \
    "${COMPOSE_PROJECT_NAME:-}" "${EDGE_UUID:-}" "${EDGE_REALITY_PRIVATE:-}" \
    "${EDGE_REALITY_PUBLIC:-}" "${EDGE_SHORT_ID:-}" "${EDGE_HY2_SNI:-}" \
    "${EDGE_MASQUERADE_URL:-}" "${EDGE_SS_PASSWORD:-}" "${EDGE_HY2_PASSWORD:-}" \
    "${EDGE_HY2_OBFS_PASSWORD:-}" "${EDGE_SUB_TOKEN:-}" "${EDGE_LOG_LEVEL:-}"; do
    env_quote "$value" >/dev/null
  done
}
validate_env_overrides

write_env() {
  local target="$1"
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
EDGE_EGRESS_IPV4=$(env_quote "$EGRESS_IPV4")

EDGE_PANEL_ACCESS=$(env_quote "$PANEL_ACCESS")
EDGE_PANEL_ALLOW=$(env_quote "$PANEL_ALLOW")
EDGE_PANEL_PORT=$(env_quote "$PANEL_PORT")
EDGE_SUBSCRIPTION_PORT=$(env_quote "$SUB_PORT")
EDGE_PROTOCOLS=$(env_quote "$PROTOCOLS")
EDGE_PANEL_USER=$(env_quote "$PANEL_USER")
EDGE_PANEL_PASSWORD=$([[ "$PANEL_ACCESS" != legacy ]] || env_quote "$PANEL_PASSWORD")

EDGE_VLESS_PORT=$(env_quote "$VLESS_PORT")
EDGE_SS_PORT=$(env_quote "$SS_PORT")
EDGE_HY2_PORT=$(env_quote "$HY2_PORT")

EDGE_SNI=$(env_quote "$SNI")
EDGE_REALITY_DEST=$(env_quote "$DEST")
EDGE_UUID=$(env_quote "${EDGE_UUID:-}")
EDGE_REALITY_PRIVATE=$(env_quote "${EDGE_REALITY_PRIVATE:-}")
EDGE_REALITY_PUBLIC=$(env_quote "${EDGE_REALITY_PUBLIC:-}")
EDGE_SHORT_ID=$(env_quote "${EDGE_SHORT_ID:-}")

EDGE_HY2_SNI=$(env_quote "${EDGE_HY2_SNI:-}")
EDGE_MASQUERADE_URL=$(env_quote "${EDGE_MASQUERADE_URL:-}")
EDGE_SS_PASSWORD=$(env_quote "${EDGE_SS_PASSWORD:-}")
EDGE_HY2_PASSWORD=$(env_quote "${EDGE_HY2_PASSWORD:-}")
EDGE_HY2_OBFS_PASSWORD=$(env_quote "${EDGE_HY2_OBFS_PASSWORD:-}")
EDGE_SUB_TOKEN=$(env_quote "${EDGE_SUB_TOKEN:-}")

EDGE_NGINX_FORWARD=$([[ $NGINX_FORWARD -eq 1 ]] && echo 1 || echo 0)
EDGE_CADDY_HTTP_PORT=$(env_quote "${CADDY_HTTP_PORT:-80}")
EDGE_NGINX_CONF=$(env_quote "$NGINX_CONF_PATH")
EDGE_NGINX_SNIPPET=$(env_quote "$NGINX_SNIPPET")
EDGE_ACME_CA=$(env_quote "$ACME_CA")

EDGE_BRAND=$(env_quote "$BRAND")
EDGE_LOCATION=$(env_quote "$LOCATION")
EDGE_NODE_PREFIX=$(env_quote "$PREFIX")
EDGE_LOG_LEVEL=$(env_quote "${EDGE_LOG_LEVEL:-warning}")

EDGE_SWAP_SIZE=$(env_quote "$SWAP_SIZE")
EDGE_SSH_DISABLE_PASSWORD=$(env_quote "$SSH_DISABLE_PASSWORD")
EOF
  } >"$target"
}

panel_url() {
  local scheme=http host="$PUBLIC_IP" port=":$PANEL_PORT" path=/
  if [[ "$PANEL_ACCESS" == private ]]; then host=127.0.0.1
  elif [[ -n "$DOMAIN" ]]; then scheme=https; host="$DOMAIN"; fi
  if [[ "$scheme:$PANEL_PORT" == https:443 || "$scheme:$PANEL_PORT" == http:80 ]]; then port=""; fi
  if [[ "$PANEL_ACCESS" != legacy ]]; then
    path="$(EDGE_DATA_DIR="$DATA_DIR" python3 "$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py" panel-path)" || return 1
  fi
  printf '%s://%s%s%s' "$scheme" "$host" "$port" "$path"
}

subscription_status() {
  if [[ $SUB_PORT != 0 ]]; then
    printf 'public HTTPS on TCP %s (subscription only)' "$SUB_PORT"
  elif [[ "$PANEL_ACCESS" == legacy ]]; then
    printf 'served on the existing panel listener'
  else
    printf 'private downloads only'
  fi
}

show_nodes() {
  local host="${DOMAIN:-$PUBLIC_IP}"
  if has_protocol vless; then printf '  VLESS REALITY:     %s:%s/tcp\n' "$host" "$VLESS_PORT"; fi
  if has_protocol ss2022; then printf '  Shadowsocks 2022:  %s:%s/tcp+udp\n' "$host" "$SS_PORT"; fi
  if has_protocol hysteria2; then printf '  Hysteria2:         %s:%s/udp\n' "$host" "$HY2_PORT"; fi
}

if [[ $OPT_DRY_RUN -eq 1 ]]; then
  cat <<EOF
${C_BOLD}EdgeStack resolved plan${C_RESET}
  mode:              $([[ -n "$DOMAIN" ]] && echo domain || echo ip)
  domain:            ${DOMAIN:-<none>}
  public IP:         $PUBLIC_IP (advertised ingress)
  egress IPv4:       ${EGRESS_IPV4:-system route}
  panel:             $(panel_url)
  panel access:      $PANEL_ACCESS
  subscription:      $(subscription_status)
$(show_nodes)
  Caddy ACME HTTP:   ${CADDY_HTTP_PORT:-n/a}
  host Nginx:        $([[ $NGINX_FORWARD -eq 1 ]] && echo forward || echo no)
  host hardening:    $OPT_HARDENING
  host firewall:     $OPT_FIREWALL
  image:             $IMAGE
EOF
  if [[ $NGINX_NEEDS_INCLUDE -eq 1 ]]; then
    warn "Nginx requires this inside the existing :80 server block: include $NGINX_SNIPPET;"
  fi
  exit 0
fi

# The .env candidate contains only overrides. The container fills empty
# credentials from existing data/secrets.json, or generates them on first boot.
ENV_CANDIDATE="$(mktemp "$ROOT/.env.tmp.XXXXXX")"
trap 'rm -f "$ENV_CANDIDATE"' EXIT
chmod 600 "$ENV_CANDIDATE"
write_env "$ENV_CANDIDATE"
export EDGE_IMAGE="$IMAGE"
candidate_compose() {
  EDGE_ENV_FILE="$ENV_CANDIDATE" "${COMPOSE[@]}" --env-file "$ENV_CANDIDATE" "$@"
}
candidate_compose config --quiet

# shellcheck source=scripts/check-image.sh
source "$ROOT/scripts/check-image.sh"
if [[ $OPT_NO_BUILD -eq 1 ]]; then
  if ! require_panel_access_image "$IMAGE" || ! require_manager_image "$IMAGE"; then
    log "pulling compatible image $IMAGE"
    candidate_compose pull
    if ! require_panel_access_image "$IMAGE" || ! require_manager_image "$IMAGE"; then
      die "build locally or use an image with panel isolation and the current management console"
    fi
  fi
else
  log "building the multi-service image (first build downloads pinned binaries)"
  candidate_compose build --pull
fi
preflight_egress_ipv4 "$IMAGE" "$EGRESS_IPV4" || die 'could not validate EDGE_EGRESS_IPV4 with the selected image; existing deployment was not changed'

if [[ $NGINX_FORWARD -eq 1 ]]; then
  configure_nginx
  ok "Nginx is forwarding ACME HTTP-01 to 127.0.0.1:${CADDY_HTTP_PORT}"
fi

mv -f "$ENV_CANDIDATE" "$ENV_FILE"
ok "wrote $ENV_FILE (mode 0600)"
mkdir -p "$DATA_DIR"
chmod 700 "$DATA_DIR"

if [[ $OPT_HARDENING -eq 1 ]]; then
  log "applying explicitly requested host hardening (BBR, sysctl, swap, fail2ban, SSH)"
  bash "$ROOT/scripts/harden.sh" --enable || warn "host hardening reported an issue"
fi
if [[ $OPT_FIREWALL -eq 1 ]]; then
  bash "$ROOT/scripts/harden.sh" --firewall-only || warn "firewall update failed"
else
  log "not modifying the host firewall; configure required public ports in your firewall or cloud security group"
fi

EDGE_ENV_FILE="$ENV_FILE" "${COMPOSE[@]}" up -d --no-build --pull never --remove-orphans

if [[ $OPT_FIREWALL -eq 1 ]]; then
  bash "$ROOT/scripts/setup-firewall.sh" "$DATA_DIR" || warn 'host firewall helper could not be installed'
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
  if [[ $ACME_ENABLED -eq 1 ]]; then
    warn "if ACME is still pending, check your DNS and public TCP 80 reachability"
  fi
  "${COMPOSE[@]}" logs --tail=80 edge-stack || true
  die "EdgeStack did not become healthy; run docker compose ps and check the logs"
fi

cat <<EOF

${C_BOLD}${C_GREEN}EdgeStack is deployed${C_RESET}

  Panel:      ${C_CYAN}$(panel_url)${C_RESET}
  Access:     ${PANEL_ACCESS}
  Subscription: $(subscription_status)
  Config:     ${ENV_FILE}
  Data:       ${DATA_DIR}

$(show_nodes)

  Credentials: $(IFS=' '; printf '%s' "${COMPOSE[*]}") exec edge-stack edge credentials
  Links / QR: $(IFS=' '; printf '%s' "${COMPOSE[*]}") exec edge-stack edge links
  Status:     $(IFS=' '; printf '%s' "${COMPOSE[*]}") exec edge-stack edge status
  Logs:       $(IFS=' '; printf '%s' "${COMPOSE[*]}") logs -f --tail=100 edge-stack
  Backup:     sudo ./scripts/backup.sh

EOF

if [[ "$PANEL_ACCESS" == private ]]; then
  printf 'On your own machine, replace SSH_USER with your SSH login and run:\n'
  printf '  ssh -N -L 127.0.0.1:%s:127.0.0.1:%s SSH_USER@%s\n\n' "$PANEL_PORT" "$PANEL_PORT" "$PUBLIC_IP"
fi
