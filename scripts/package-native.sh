#!/usr/bin/env bash
# Build a small, architecture-neutral GitHub Release asset. The native installer
# will still download only the selected, checksum-pinned upstream binaries.
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
out="${1:?usage: package-native.sh OUTPUT_DIR}"
mkdir -p "$out"
out="$(cd -- "$out" && pwd)"
asset="$out/edge-stack-install.sh"
stage="$(mktemp -d)"
trap 'rm -rf -- "$stage"' EXIT
cd "$ROOT"
COPYFILE_DISABLE=1 tar --format=ustar -cf "$stage/native.tar" \
  install-native.sh LICENSE native/edge-stack native/edge-stack.service native/edge-stack.openrc native/environment native/qrencode native/start \
  docker/fetch-tools.sh docker/rootfs/etc/supervisord.conf scripts/setup-firewall.sh scripts/edge-firewall.py \
  docker/rootfs/usr/local/bin/edge docker/rootfs/usr/local/bin/edge-healthcheck \
  docker/rootfs/usr/local/lib/edge-stack/edge.py docker/rootfs/usr/local/lib/edge-stack/manager/*.py \
  docker/rootfs/usr/share/edge-stack/panel.template.html docker/rootfs/usr/share/edge-stack/manager/*
gzip -n "$stage/native.tar"

{
  printf '#!/usr/bin/env bash\n# EdgeStack native installer (embedded source archive).\n'
  printf 'archive_sha=%s\n' "$(sha256sum < "$stage/native.tar.gz" | cut -d ' ' -f 1)"
  printf '%s\n' 'set -Eeuo pipefail' \
    'work="$(mktemp -d)"' \
    'trap '\''rm -rf -- "$work"'\'' EXIT' \
    'base64 -d > "$work/native.tar.gz" <<'\''EDGESTACK_ARCHIVE'\'''
  base64 < "$stage/native.tar.gz" | fold -w 76
  printf '\n%s\n' 'EDGESTACK_ARCHIVE' \
    '[[ "$(sha256sum < "$work/native.tar.gz" | cut -d " " -f 1)" == "$archive_sha" ]] || {' \
    '  printf "%s\n" "Installer payload checksum failed; download a fresh copy." >&2; exit 1' \
    '}' \
    'tar -xzf "$work/native.tar.gz" -C "$work"' \
    'EDGE_INSTALLER_NAME="${0##*/}" bash "$work/install-native.sh" "$@"'
} > "$asset"
chmod 0755 "$asset"
(cd "$out" && sha256sum edge-stack-install.sh > edge-stack-install.sh.sha256)
cp scripts/setup-firewall.sh "$out/edge-firewall-install.sh"
cp scripts/edge-firewall.py "$out/edge-firewall.py"
