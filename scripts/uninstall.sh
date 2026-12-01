#!/usr/bin/env bash
# Stop/remove EdgeStack. Source code, backups and host hardening are kept unless
# explicitly requested.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PURGE=0
REMOVE_NGINX=0
REMOVE_HARDENING=0
ASSUME_YES=0
while (($#)); do
  case "$1" in
    --purge) PURGE=1; shift ;;
    --remove-nginx) REMOVE_NGINX=1; shift ;;
    --remove-hardening) REMOVE_HARDENING=1; shift ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help)
      cat <<'EOF'
usage: scripts/uninstall.sh [options]
  --purge              also delete .env and data/ (secrets, certificates, panel)
  --remove-nginx       remove the managed Nginx snippet/dedicated file
  --remove-hardening   run scripts/harden.sh --revert (keeps packages/firewall)
  --yes                do not prompt
EOF
      exit 0
      ;;
    *) printf 'unknown option: %s\n' "$1" >&2; exit 2 ;;
  esac
done

log() { printf '[uninstall] %s\n' "$*"; }
warn() { printf '[uninstall] WARN: %s\n' "$*" >&2; }

[[ $EUID -eq 0 ]] || { printf 'run as root\n' >&2; exit 1; }

if [[ $ASSUME_YES -eq 0 ]]; then
  printf 'Stop and remove the EdgeStack container?'
  [[ $PURGE -eq 1 ]] && printf ' This also deletes .env and data/ permanently.'
  printf ' [y/N] '
  read -r answer
  case "$answer" in y|Y|yes|YES) ;; *) echo "cancelled"; exit 0 ;; esac
fi

if command -v docker >/dev/null 2>&1; then
  if docker compose version >/dev/null 2>&1; then
    docker compose down --remove-orphans || true
  fi
  # Compose may fail when .env is already gone or the container was created
  # outside this project directory; always remove our fixed-name container.
  docker rm -f edge-stack >/dev/null 2>&1 || true
fi

if [[ $REMOVE_NGINX -eq 1 ]]; then
  for file in \
    "$(grep -s '^EDGE_NGINX_CONF=' .env | cut -d= -f2- | tr -d '"' || true)" \
    "$(grep -s '^EDGE_NGINX_SNIPPET=' .env | cut -d= -f2- | tr -d '"' || true)"; do
    [[ -n "$file" && -f "$file" ]] || continue
    if grep -q 'Managed by EdgeStack' "$file"; then
      rm -f "$file"
      log "removed $file"
    else
      warn "not removing unmanaged file: $file"
    fi
  done
  if command -v nginx >/dev/null 2>&1; then
    if nginx -t 2>/dev/null; then
      systemctl reload nginx >/dev/null 2>&1 || nginx -s reload || true
    else
      warn "nginx -t fails; remove the EdgeStack include line manually"
    fi
  fi
else
  warn "Nginx ACME forwarding files were kept; use --remove-nginx to remove them"
fi

if [[ $REMOVE_HARDENING -eq 1 ]]; then
  bash scripts/harden.sh --revert || true
fi

if [[ $PURGE -eq 1 ]]; then
  rm -rf "$ROOT/data" "$ROOT/.env"
  log "removed .env and data/"
fi

cat <<EOF
[uninstall] container removed.
  Source:      $ROOT (kept)
  Backups:     $ROOT/backups (kept)
  Hardening:   $([[ $REMOVE_HARDENING -eq 1 ]] && echo reverted || echo kept)
  Docker image: kept; remove manually if desired
EOF
