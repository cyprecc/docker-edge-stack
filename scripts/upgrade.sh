#!/usr/bin/env bash
# Rebuild/pull the image and recreate the container with a pre-upgrade backup.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

NO_BACKUP=0
NO_BUILD=0
while (($#)); do
  case "$1" in
    --no-backup) NO_BACKUP=1; shift ;;
    --no-build) NO_BUILD=1; shift ;;
    -h|--help)
      echo "usage: $0 [--no-backup] [--no-build]"
      exit 0
      ;;
    *) printf 'unknown option: %s\n' "$1" >&2; exit 2 ;;
  esac
done

log() { printf '[upgrade] %s\n' "$*"; }
die() { printf '[upgrade] ERROR: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root"
[[ -f .env ]] || die "missing .env; deploy first"
set -a
# shellcheck disable=SC1091
source .env
set +a
command -v docker >/dev/null 2>&1 || die "Docker is not installed"
if docker compose version >/dev/null 2>&1; then
  COMPOSE=(docker compose)
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE=(docker-compose)
else
  die "Docker Compose v2 is not available"
fi

if [[ $NO_BACKUP -eq 0 ]]; then
  bash scripts/backup.sh
fi

image="${EDGE_IMAGE:-edge-stack:local}"
if docker image inspect "$image" >/dev/null 2>&1; then
  docker tag "$image" edge-stack:rollback
  log "tagged current image as edge-stack:rollback"
fi

if [[ $NO_BUILD -eq 1 ]]; then
  "${COMPOSE[@]}" pull || true
else
  "${COMPOSE[@]}" build --pull
fi
"${COMPOSE[@]}" up -d --remove-orphans

health="unknown"
for _ in $(seq 1 60); do
  health="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' edge-stack 2>/dev/null || echo missing)"
  case "$health" in
    healthy|unhealthy|exited|dead) break ;;
  esac
  sleep 2
done

if [[ "$health" != "healthy" ]]; then
  printf '[upgrade] WARN: health is %s\n' "$health" >&2
  "${COMPOSE[@]}" logs --tail=80 edge-stack || true
  cat >&2 <<'EOF'
[upgrade] The previous image is tagged edge-stack:rollback.
[upgrade] To roll back:
  EDGE_IMAGE=edge-stack:rollback docker compose up -d --force-recreate
EOF
  exit 1
fi

log "upgrade complete; image: $image"
"${COMPOSE[@]}" exec -T edge-stack edge info 2>/dev/null || true
