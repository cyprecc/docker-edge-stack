#!/usr/bin/env bash
# Sourced by deploy.sh. All assignments run in the caller, not a subshell.

# Compare transport and port separately. Treat all bindings conservatively as
# occupying their port: most EdgeStack listeners use wildcard addresses.
port_rows() {
  local port="$1" proto="$2" row rest pid owned
  while IFS= read -r row; do
    [[ -n "$row" ]] || continue
    # Ignore only sockets whose reported owners are all in the previous
    # container for this Compose project. Unknown owners remain conflicts.
    rest="$row"; owned=0
    while [[ "$rest" =~ pid=([0-9]+) ]]; do
      pid="${BASH_REMATCH[1]}"
      if [[ "$PORT_OWNED_PIDS" != *" $pid "* ]]; then
        owned=0
        break
      fi
      owned=1
      rest="${rest#*pid=$pid}"
    done
    if [[ "$owned" == 0 ]]; then printf '%s\n' "$row"; fi
  done < <(awk -v port="$port" -v proto="$proto" \
    '$1 == proto && $5 ~ (":" port "$")' <<<"$PORT_LISTENERS")
}

port_available() {
  local port="$1" transports="$2"
  if [[ "$transports" == *tcp* ]]; then
    [[ "$PORT_USED_TCP" != *" $port "* && -z "$(port_rows "$port" tcp)" ]] || return 1
  fi
  if [[ "$transports" == *udp* ]]; then
    [[ "$PORT_USED_UDP" != *" $port "* && -z "$(port_rows "$port" udp)" ]] || return 1
  fi
  return 0
}

assign_port() {
  local target="$1" preferred="$2" transports="$3" explicit="$4" label="$5" chosen
  chosen="$preferred"
  if ! port_available "$chosen" "$transports"; then
    if [[ "$explicit" == 1 ]]; then
      port_rows "$chosen" tcp >&2
      port_rows "$chosen" udp >&2
      die "$label port $chosen/$transports is already in use or reserved by another EdgeStack listener"
    fi
    chosen=$((preferred + 1))
    if (( chosen < 1024 )); then chosen=1024; fi
    while (( chosen <= 65535 )) && ! port_available "$chosen" "$transports"; do
      chosen=$((chosen + 1))
    done
    (( chosen <= 65535 )) || die "no free $transports port found for $label"
    warn "$label: $preferred/$transports busy, auto-selected $chosen/$transports"
  fi

  if [[ "$transports" == *tcp* ]]; then PORT_USED_TCP+=" $chosen "; fi
  if [[ "$transports" == *udp* ]]; then PORT_USED_UDP+=" $chosen "; fi
  printf -v "$target" '%s' "$chosen"
}
