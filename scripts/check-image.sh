#!/usr/bin/env bash
# Sourced by deploy/upgrade/restore before they activate an image. Pre-policy
# images ignore EDGE_PANEL_ACCESS and must not silently open the dashboard.
require_panel_access_image() {
  local version
  version="$(docker image inspect -f '{{index .Config.Labels "io.edgestack.panel-access"}}' "$1" 2>/dev/null)" || return 1
  if [[ "$version" != 1 ]]; then
    printf 'Image %s does not declare panel access support.\n' "$1" >&2
    return 1
  fi
}

require_manager_image() {
  local version
  version="$(docker image inspect -f '{{index .Config.Labels "io.edgestack.manager"}}' "$1" 2>/dev/null)" || return 1
  [[ "$version" == 3 ]]
}

preflight_egress_ipv4() {
  local image="$1" address="$2"
  [[ -n "$address" ]] || return 0
  # Use the same host network as Compose. A pre-binding image has no such command.
  docker run --rm --network host --cap-drop ALL --security-opt no-new-privileges:true \
    -e "EDGE_EGRESS_IPV4=$address" --entrypoint python3 "$image" \
    /usr/local/lib/edge-stack/edge.py egress-preflight
}
