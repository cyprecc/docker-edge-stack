"""Explicit source binding. Node addresses and provider NAT are separate facts."""
from __future__ import annotations

import ipaddress
import json
import subprocess


def settings() -> str:
    import edge

    raw = edge.env("EDGE_EGRESS_IPV4")
    if not raw:
        return ""
    try:
        address = ipaddress.IPv4Address(raw)
    except ValueError as exc:
        raise edge.ConfigError("EDGE_EGRESS_IPV4 must be a local IPv4 address") from exc
    if address.is_loopback or address.is_multicast or address.is_link_local or address.is_reserved or address.is_unspecified:
        raise edge.ConfigError("EDGE_EGRESS_IPV4 must be an IPv4 address on a non-loopback interface")
    try:
        assigned = interfaces()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise edge.ConfigError("could not verify that EDGE_EGRESS_IPV4 is assigned locally") from exc
    if str(address) not in assigned:
        raise edge.ConfigError("EDGE_EGRESS_IPV4 is not assigned in the service network namespace; use the local address, not an external NAT IP")
    return str(address)


def ss_native_ipv6_networks() -> tuple[str, ...]:
    # shadowsocks-rust checks every IPv4 target against IPv6 ACL entries as its
    # IPv4-mapped equivalent too. Blocking ::/0 would therefore break IPv4.
    return tuple(str(net) for net in ipaddress.IPv6Network("::/0").address_exclude(ipaddress.IPv6Network("::ffff:0:0/96")))


def interfaces() -> set[str]:
    result = subprocess.run(["ip", "-j", "-4", "addr", "show", "scope", "global"],
                            capture_output=True, text=True, timeout=4, check=True)
    return {entry["local"] for iface in json.loads(result.stdout) if iface.get("ifname") != "lo"
            for entry in iface.get("addr_info", []) if entry.get("family") == "inet" and entry.get("local")}
