#!/usr/bin/env bash
# Create a private backup of the EdgeStack configuration and runtime data.
set -Eeuo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ENV_FILE="$ROOT/.env"
DATA_DIR="$ROOT/data"
BACKUP_DIR="${EDGE_BACKUP_DIR:-$ROOT/backups}"

log() { printf '[backup] %s\n' "$*"; }
die() { printf '[backup] ERROR: %s\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "run as root"
[[ -f "$ENV_FILE" ]] || die "missing $ENV_FILE; deploy first"
[[ -d "$DATA_DIR" ]] || die "missing $DATA_DIR; deploy first"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

stamp="$(date -u '+%Y%m%d-%H%M%S')"
archive="$BACKUP_DIR/edge-stack-${stamp}.tar.gz"
tmp="${archive}.tmp"

# Logs and the ACME HTTP redirect access log can be large and are not needed
# for restore. Certificates, ACME account data, secrets and panel files are
# included.
tar -czf "$tmp" \
  --exclude='data/logs' \
  --exclude='data/logs/*' \
  .env data

chmod 600 "$tmp"
mv -f "$tmp" "$archive"
tar -tzf "$archive" >/dev/null

log "created $archive"
log "size: $(du -h "$archive" | awk '{print $1}')"
log "keep this archive private; it contains node and panel credentials"
