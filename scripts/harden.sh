#!/usr/bin/env bash
# Idempotent, opt-in host hardening for EdgeStack.
#
# It deliberately does NOT disable SSH password authentication unless a
# non-empty authorized_keys file already exists AND EDGE_SSH_DISABLE_PASSWORD=1.
set -Eeuo pipefail
IFS=$'\n\t'

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="$ROOT/.env"
SYSCTL_FILE="/etc/sysctl.d/99-edge-stack.conf"
SSH_FILE="/etc/ssh/sshd_config.d/99-edge-stack.conf"
SSH_PASSWORD_FILE="/etc/ssh/sshd_config.d/99-edge-stack-password.conf"
FAIL2BAN_JAIL="/etc/fail2ban/jail.d/99-edge-stack.local"
JOURNALD_FILE="/etc/systemd/journald.conf.d/99-edge-stack.conf"

log()  { printf '[harden] %s\n' "$*"; }
warn() { printf '[harden] WARN: %s\n' "$*" >&2; }
die()  { printf '[harden] ERROR: %s\n' "$*" >&2; exit 1; }

# Defaults used when .env is not present yet.
EDGE_DOMAIN=""
EDGE_VLESS_PORT=443; EDGE_HY2_PORT=443; EDGE_SS_PORT=8443
EDGE_PANEL_PORT=2087
EDGE_PANEL_ACCESS=; EDGE_SUBSCRIPTION_PORT=0; EDGE_PROTOCOLS=
EDGE_SWAP_SIZE=2G
EDGE_SSH_DISABLE_PASSWORD=0
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

# deploy.sh writes concrete values, but a hand-edited .env may leave some empty.
: "${EDGE_PANEL_PORT:=2087}"
: "${EDGE_VLESS_PORT:=443}"
: "${EDGE_SS_PORT:=8443}"
: "${EDGE_HY2_PORT:=443}"
if [[ "${1:-}" == --firewall-only ]]; then
  EDGE_CONFIG="$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py"
  EDGE_PANEL_ACCESS="$(EDGE_PANEL_ACCESS="$EDGE_PANEL_ACCESS" EDGE_DATA_DIR="$ROOT/data" python3 "$EDGE_CONFIG" panel-access)"
  EDGE_PROTOCOLS="$(EDGE_PROTOCOLS="$EDGE_PROTOCOLS" EDGE_DATA_DIR="$ROOT/data" python3 "$EDGE_CONFIG" protocols)"
fi
: "${EDGE_SWAP_SIZE:=2G}"
: "${EDGE_SSH_DISABLE_PASSWORD:=0}"

[[ $EUID -eq 0 ]] || die "run as root"

have() { command -v "$1" >/dev/null 2>&1; }

apt_install() {
  have apt-get || return 1
  DEBIAN_FRONTEND=noninteractive apt-get update -qq || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$@" || return 1
}

supports_bbr() {
  [[ -r /proc/sys/net/ipv4/tcp_available_congestion_control ]] || return 1
  grep -qw bbr /proc/sys/net/ipv4/tcp_available_congestion_control
}

enable_sysctl() {
  local cc="bbr" qdisc="fq"
  if ! supports_bbr; then
    warn "kernel does not advertise BBR; falling back to cubic"
    cc="cubic"; qdisc="fq_codel"
  fi
  cat >"$SYSCTL_FILE" <<EOF
# Managed by EdgeStack. Revert with scripts/harden.sh --revert.
# Throughput / latency
net.core.default_qdisc = ${qdisc}
net.ipv4.tcp_congestion_control = ${cc}
net.ipv4.tcp_fastopen = 3
net.ipv4.tcp_mtu_probing = 1
net.ipv4.tcp_slow_start_after_idle = 0
net.ipv4.tcp_notsent_lowat = 131072
net.ipv4.tcp_tw_reuse = 1
net.ipv4.tcp_fin_timeout = 15
net.ipv4.tcp_keepalive_time = 600
net.ipv4.tcp_keepalive_intvl = 30
net.ipv4.tcp_keepalive_probes = 5
net.core.somaxconn = 4096
net.core.netdev_max_backlog = 4096
net.ipv4.tcp_max_syn_backlog = 8192
net.ipv4.ip_local_port_range = 10000 65000
net.core.rmem_max = 16777216
net.core.wmem_max = 16777216
net.ipv4.tcp_rmem = 4096 87380 16777216
net.ipv4.tcp_wmem = 4096 65536 16777216
fs.file-max = 1048576
vm.swappiness = 10
vm.vfs_cache_pressure = 50

# Hardening
kernel.kptr_restrict = 2
kernel.dmesg_restrict = 1
kernel.yama.ptrace_scope = 1
net.ipv4.tcp_syncookies = 1
net.ipv4.icmp_echo_ignore_broadcasts = 1
net.ipv4.conf.all.rp_filter = 1
net.ipv4.conf.default.rp_filter = 1
net.ipv4.conf.all.accept_redirects = 0
net.ipv4.conf.default.accept_redirects = 0
net.ipv4.conf.all.secure_redirects = 0
net.ipv4.conf.default.secure_redirects = 0
net.ipv4.conf.all.send_redirects = 0
net.ipv4.conf.default.send_redirects = 0
net.ipv4.conf.all.accept_source_route = 0
net.ipv6.conf.all.accept_redirects = 0
net.ipv6.conf.default.accept_redirects = 0
net.ipv6.conf.all.accept_source_route = 0
net.ipv6.conf.default.accept_source_route = 0
EOF
  chmod 644 "$SYSCTL_FILE"
  sysctl -p "$SYSCTL_FILE" >/dev/null 2>&1 || warn "some sysctl keys were not applied"
  local active
  active="$(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || true)"
  log "TCP congestion control: ${active:-unknown}"
}

enable_swap() {
  local size="${EDGE_SWAP_SIZE:-2G}"
  if [[ "$size" == "0" || "$size" == "off" || -z "$size" ]]; then
    log "swap creation disabled by EDGE_SWAP_SIZE"
    return
  fi
  if [[ ! "$size" =~ ^[1-9][0-9]*[MG]$ ]]; then
    warn "invalid EDGE_SWAP_SIZE=$size; expected e.g. 2G"
    return
  fi
  if swapon --show --noheadings 2>/dev/null | grep -q .; then
    log "swap already active; skipping /swapfile creation"
  else
    local size_mb=0 free_mb=0
    if [[ "$size" == *G ]]; then size_mb=$(( ${size%G} * 1024 )); else size_mb=${size%M}; fi
    free_mb="$(df -Pk / | awk 'NR==2 {print int($4/1024)}')"
    if (( free_mb < size_mb + 512 )); then
      warn "not enough free disk for a ${size} swapfile (${free_mb} MiB free); skipping"
    else
      if [[ ! -f /swapfile ]]; then
        log "creating /swapfile (${size})"
        fallocate -l "$size" /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count="$size_mb" status=none
        chmod 600 /swapfile
        mkswap /swapfile >/dev/null
      fi
      swapon /swapfile 2>/dev/null || true
    fi
  fi
  if [[ -f /swapfile ]] && ! grep -qE '^/swapfile[[:space:]]' /etc/fstab; then
    printf '\n# EdgeStack swap\n/swapfile none swap sw 0 0\n' >>/etc/fstab
  fi
  chmod 600 /swapfile 2>/dev/null || true
}

ssh_port() {
  local port=""
  if have sshd; then
    port="$(sshd -T 2>/dev/null | awk '$1 == "port" {print $2; exit}' || true)"
  fi
  printf '%s' "${port:-22}"
}

firewall_ports() {
  printf '%s/tcp\n' "$(ssh_port)"
  if [[ "$EDGE_PANEL_ACCESS" == legacy ]]; then
    printf '%s/tcp\n' "$EDGE_PANEL_PORT"
  fi
  case ",$EDGE_PROTOCOLS," in *,vless,*) printf '%s/tcp\n' "$EDGE_VLESS_PORT" ;; esac
  case ",$EDGE_PROTOCOLS," in *,ss2022,*) printf '%s/tcp\n%s/udp\n' "$EDGE_SS_PORT" "$EDGE_SS_PORT" ;; esac
  case ",$EDGE_PROTOCOLS," in *,hysteria2,*) printf '%s/udp\n' "$EDGE_HY2_PORT" ;; esac
  if [[ -n "$EDGE_DOMAIN" && ( "$EDGE_PANEL_ACCESS" != private || "${EDGE_SUBSCRIPTION_PORT:-0}" != 0 ) ]]; then
    printf '80/tcp\n'
  fi
  if [[ "${EDGE_SUBSCRIPTION_PORT:-0}" != 0 ]]; then
    printf '%s/tcp\n' "$EDGE_SUBSCRIPTION_PORT"
  fi
}

enable_firewall() {
  local ports port
  mapfile -t ports < <(firewall_ports | awk '!seen[$0]++')
  if have firewall-cmd && systemctl is-active --quiet firewalld 2>/dev/null; then
    log "adding required ports to the default firewalld zone"
    for port in "${ports[@]}"; do
      firewall-cmd --add-port="$port" >/dev/null || return 1
      firewall-cmd --permanent --add-port="$port" >/dev/null || return 1
    done
    return
  fi
  if ! have ufw || ! LC_ALL=C ufw status | grep -q '^Status: active$'; then
    warn "no active UFW/firewalld found; configure your firewall or cloud security group manually"
    return
  fi
  log "adding required ports to existing UFW policy"
  for port in "${ports[@]}"; do
    ufw allow "$port" >/dev/null || return 1
  done
  log "allowed $(printf '%s ' "${ports[@]}")"
}

enable_fail2ban() {
  if ! have fail2ban-client; then
    if ! apt_install fail2ban; then
      warn "fail2ban is unavailable; SSH brute-force jail was not installed"
      return
    fi
  fi
  mkdir -p "$(dirname "$FAIL2BAN_JAIL")"
  cat >"$FAIL2BAN_JAIL" <<'EOF'
# Managed by EdgeStack. Revert with scripts/harden.sh --revert.
[DEFAULT]
bantime = 1h
findtime = 10m
maxretry = 4
backend = systemd

[sshd]
enabled = true
maxretry = 3
EOF
  chmod 644 "$FAIL2BAN_JAIL"
  if ! fail2ban-client -t >/tmp/edge-stack-fail2ban-test.log 2>&1; then
    warn "fail2ban configuration test failed; disabling the managed jail"
    mv -f "$FAIL2BAN_JAIL" "${FAIL2BAN_JAIL}.disabled" || true
    rm -f /tmp/edge-stack-fail2ban-test.log
    return
  fi
  rm -f /tmp/edge-stack-fail2ban-test.log
  systemctl enable --now fail2ban >/dev/null 2>&1 || service fail2ban start >/dev/null 2>&1 || true
  systemctl restart fail2ban >/dev/null 2>&1 || service fail2ban restart >/dev/null 2>&1 || true
  log "fail2ban SSH jail enabled"
}

enable_ssh() {
  mkdir -p "$(dirname "$SSH_FILE")"
  cat >"$SSH_FILE" <<'EOF'
# Managed by EdgeStack. Password authentication is intentionally untouched.
MaxAuthTries 3
LoginGraceTime 20
PermitEmptyPasswords no
X11Forwarding no
ClientAliveInterval 300
ClientAliveCountMax 2
EOF
  chmod 644 "$SSH_FILE"
  if ! sshd -t 2>/dev/null; then
    warn "sshd configuration test failed; removing the managed SSH file"
    rm -f "$SSH_FILE"
    return
  fi
  systemctl reload ssh >/dev/null 2>&1 || systemctl reload sshd >/dev/null 2>&1 || true
  log "SSH keepalive / auth-attempt limits applied (password login unchanged)"

  if [[ "${EDGE_SSH_DISABLE_PASSWORD:-0}" == "1" ]]; then
    local keys="/root/.ssh/authorized_keys"
    if [[ ! -s "$keys" ]] || ! grep -qvE '^[[:space:]]*(#|$)' "$keys"; then
      warn "EDGE_SSH_DISABLE_PASSWORD=1 ignored: /root/.ssh/authorized_keys is empty"
      rm -f "$SSH_PASSWORD_FILE"
      return
    fi
    cat >"$SSH_PASSWORD_FILE" <<'EOF'
# Managed by EdgeStack: password login disabled after an authorized key existed.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
    chmod 644 "$SSH_PASSWORD_FILE"
    if ! sshd -t 2>/dev/null; then
      warn "sshd rejected the password-disabling file; removing it"
      rm -f "$SSH_PASSWORD_FILE"
      return
    fi
    systemctl reload ssh >/dev/null 2>&1 || systemctl reload sshd >/dev/null 2>&1 || true
    warn "SSH password login is now disabled. Keep this session open and test key login in another terminal."
  fi
}

enable_journald() {
  mkdir -p "$(dirname "$JOURNALD_FILE")"
  cat >"$JOURNALD_FILE" <<'EOF'
# Managed by EdgeStack.
[Journal]
SystemMaxUse=200M
RuntimeMaxUse=50M
MaxRetentionSec=2week
EOF
  chmod 644 "$JOURNALD_FILE"
  systemctl restart systemd-journald >/dev/null 2>&1 || true
  log "journald size limits applied"
}

show_status() {
  printf '%-24s %s\n' "sysctl file" "$([[ -f $SYSCTL_FILE ]] && echo present || echo absent)"
  printf '%-24s %s\n' "BBR" "$(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || echo unknown)"
  printf '%-24s %s\n' "qdisc" "$(sysctl -n net.core.default_qdisc 2>/dev/null || echo unknown)"
  printf '%-24s %s\n' "swap" "$(swapon --show --noheadings 2>/dev/null | awk '{print $1 " " $3}' | paste -sd ', ' -)"
  if have ufw; then
    printf '%-24s %s\n' "ufw" "$(ufw status 2>/dev/null | head -n1)"
  elif have firewall-cmd; then
    printf '%-24s %s\n' "firewalld" "$(systemctl is-active firewalld 2>/dev/null || true)"
  fi
  printf '%-24s %s\n' "fail2ban" "$(systemctl is-active fail2ban 2>/dev/null || true)"
  printf '%-24s %s\n' "ssh limits" "$([[ -f $SSH_FILE ]] && echo present || echo absent)"
  printf '%-24s %s\n' "ssh password file" "$([[ -f $SSH_PASSWORD_FILE ]] && echo present || echo absent)"
}

revert() {
  log "reverting files managed by EdgeStack (firewall rules and packages are kept)"
  rm -f "$SYSCTL_FILE" "$SSH_FILE" "$SSH_PASSWORD_FILE" "$FAIL2BAN_JAIL" "$JOURNALD_FILE"
  if [[ -f /swapfile ]] && grep -qE '^/swapfile[[:space:]]' /etc/fstab; then
    swapoff /swapfile 2>/dev/null || true
    sed -i.bak '\|^# EdgeStack swap$|d;\|^/swapfile[[:space:]]|d' /etc/fstab
    rm -f /swapfile /etc/fstab.bak
    log "removed the EdgeStack /swapfile"
  fi
  sysctl --system >/dev/null 2>&1 || true
  systemctl restart systemd-journald >/dev/null 2>&1 || true
  systemctl reload ssh >/dev/null 2>&1 || systemctl reload sshd >/dev/null 2>&1 || true
  fail2ban-client reload >/dev/null 2>&1 || true
  log "kept UFW/firewalld rules; remove them manually if this host no longer runs EdgeStack"
}

case "${1:-}" in
  --enable)
    enable_sysctl
    enable_swap
    enable_fail2ban
    enable_ssh
    enable_journald
    show_status
    ;;
  --firewall-only)
    enable_firewall
    ;;
  --status)
    show_status
    ;;
  --revert)
    revert
    ;;
  *)
    echo "usage: $0 --enable|--firewall-only|--status|--revert" >&2
    exit 2
    ;;
esac
