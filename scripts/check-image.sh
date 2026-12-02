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
