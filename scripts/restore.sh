#!/usr/bin/env bash
# Restore an EdgeStack backup archive into this project directory.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ASSUME_YES=0
ARCHIVE=""
while (($#)); do
  case "$1" in
    --yes|-y) ASSUME_YES=1; shift ;;
    -*) printf 'unknown option: %s\n' "$1" >&2; exit 2 ;;
    *) ARCHIVE="$1"; shift ;;
  esac
done

log() { printf '[restore] %s\n' "$*"; }
die() { printf '[restore] ERROR: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root"
[[ -n "$ARCHIVE" && -f "$ARCHIVE" ]] || die "usage: $0 [--yes] /path/to/edge-stack-*.tar.gz"
tar -tzf "$ARCHIVE" >/dev/null || die "not a readable tar.gz archive"
if tar -tzf "$ARCHIVE" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
  die "archive contains unsafe absolute or parent paths"
fi

if [[ $ASSUME_YES -eq 0 ]]; then
  printf 'This will stop EdgeStack and overwrite .env/data in %s. Continue? [y/N] ' "$ROOT"
  read -r answer
  case "$answer" in y|Y|yes|YES) ;; *) die "cancelled" ;; esac
fi

if command -v docker >/dev/null 2>&1; then
  if docker ps -q -f 'name=^/edge-stack$' | grep -q .; then
    log "stopping edge-stack"
    docker stop edge-stack >/dev/null 2>&1 || true
  fi
  docker rm -f edge-stack >/dev/null 2>&1 || true
fi

# Safety copy of the current state before overwriting it.
if [[ -f .env || -d data ]]; then
  stamp="$(date -u '+%Y%m%d-%H%M%S')"
  mkdir -p backups
  chmod 700 backups
  tar -czf "backups/pre-restore-${stamp}.tar.gz" .env data 2>/dev/null || true
  chmod 600 "backups/pre-restore-${stamp}.tar.gz" 2>/dev/null || true
  log "saved current state to backups/pre-restore-${stamp}.tar.gz"
fi

log "extracting $ARCHIVE"
tar -xzf "$ARCHIVE" -C "$ROOT"
chmod 600 .env
find data -type d -exec chmod 700 {} + 2>/dev/null || true
find data -type f -exec chmod 600 {} + 2>/dev/null || true
find data/panel -type f -exec chmod 644 {} + 2>/dev/null || true

if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
  if ! (
    set -a
    # shellcheck disable=SC1091
    source .env
    set +a
    access="$(EDGE_DATA_DIR="$ROOT/data" python3 "$ROOT/docker/rootfs/usr/local/lib/edge-stack/edge.py" panel-access)" || exit 1
    # shellcheck source=scripts/check-image.sh
    source "$ROOT/scripts/check-image.sh"
    image="${EDGE_IMAGE:-edge-stack:local}"
    if [[ "$access" == private ]]; then
      require_panel_access_image "$image" || exit 1
    fi
    if [[ -f "$ROOT/data/management.sqlite3" ]]; then
      require_manager_image "$image" || exit 1
    fi
    preflight_egress_ipv4 "$image" "${EDGE_EGRESS_IPV4:-}" || exit 1
    log "starting EdgeStack"
    docker compose up -d --no-build --pull never --remove-orphans
  ); then
    die "files restored but the container was not started; confirm the image and run sudo ./deploy.sh"
  fi
  log "restore complete; check: docker compose exec edge-stack edge status"
else
  log "restore complete; start with: docker compose up -d"
fi
