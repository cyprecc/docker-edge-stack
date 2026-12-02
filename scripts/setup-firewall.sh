#!/usr/bin/env bash
# Explicit host opt-in; never called by the dashboard or by a container.
set -Eeuo pipefail
umask 022
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
[[ $EUID == 0 && $# == 1 ]] || { echo 'Usage: sudo setup-firewall.sh /absolute/edgestack/data' >&2; exit 1; }
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
data="$(realpath -e -- "$1")"
[[ "$data" =~ ^/[A-Za-z0-9_./-]+$ && "$data" != / && -d "$data" ]] || { echo 'Use a dedicated data directory with a simple absolute path.' >&2; exit 1; }
state=/var/lib/edge-firewall
service=/etc/systemd/system/edge-firewall.service
test -x /usr/bin/python3 && command -v ss >/dev/null || { echo 'Install Python 3 and iproute2 (ss) on the host.' >&2; exit 1; }
install -d -m 0700 "$state"
if [[ -f "$state/data" && "$(<"$state/data")" != "$data" ]]; then
  echo 'The firewall helper already owns a different EdgeStack deployment.' >&2
  exit 1
fi
printf '%s\n' "$data" > "$state/data"
install -m 0755 "$root/edge-firewall.py" /usr/local/sbin/edge-firewall
if [[ -d /run/systemd/system ]]; then
  printf '%s\n' '[Unit]' 'Description=EdgeStack managed node ports' 'After=network-online.target firewalld.service ufw.service' \
    '[Service]' "ExecStart=/usr/local/sbin/edge-firewall $data $state/rules.json" 'Restart=on-failure' 'RestartSec=4s' \
    'NoNewPrivileges=yes' '[Install]' 'WantedBy=multi-user.target' > "$service"
  systemctl daemon-reload
  systemctl enable edge-firewall.service
  systemctl restart edge-firewall.service
elif [[ -d /run/openrc && -x /sbin/openrc-run ]]; then
  service=/etc/init.d/edge-firewall
  printf '%s\n' '#!/sbin/openrc-run' 'description="EdgeStack managed node ports"' 'supervisor=supervise-daemon' \
    'command=/usr/local/sbin/edge-firewall' "command_args=\"$data $state/rules.json\"" 'respawn_delay=4' \
    'pidfile=/run/edge-firewall.pid' 'depend() { need net; after ufw firewalld; }' > "$service"
  chmod 0755 "$service"
  rc-update add edge-firewall default
  rc-service edge-firewall restart
else
  echo 'This helper needs systemd or OpenRC.' >&2
  exit 1
fi
printf '%s\n' 'Host helper enabled for active UFW or firewalld. It does not open cloud security groups.'
