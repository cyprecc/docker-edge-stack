"""Shared sing-box server and portable client exports (no network at render time)."""
from __future__ import annotations

import json
from pathlib import Path

import edge
from manager import store


def active_inbounds(runtime: dict, state: dict, revoked: set[str]):
    if "singbox" not in runtime["protocols"]:
        return
    for item in state["inbounds"]:
        if store.protocol(item) in store.SING_PROTOCOLS and item["enabled"]:
            devices = store.permitted_devices(state, item["id"], revoked)
            if devices:
                yield item, devices


def server_config(runtime: dict, entries: list) -> str:
    inbounds = []
    for item, devices in entries:
        kind = store.protocol(item)
        users = [{"name": user["id"], "password": user["credential"]} for user in devices]
        tls = {"enabled": True, "certificate_path": runtime["node_tls_cert"], "key_path": runtime["node_tls_key"],
               "min_version": "1.3"}
        inbound = {"type": kind, "tag": "managed-" + item["id"], "listen": "0.0.0.0",
                   "listen_port": item["port"], "users": users, "tls": tls}
        if kind == "tuic":
            for user, device in zip(users, devices):
                user["uuid"] = device["uuid"]
            inbound.update(congestion_control="cubic", zero_rtt_handshake=False)
            tls["alpn"] = ["h3"]
        inbounds.append(inbound)
    # Resolve with the host resolver before checking destination addresses so
    # names which lead back to the host/metadata networks also hit the ACL.
    outbound = {"type": "direct", "tag": "internet"}
    resolve = {"action": "resolve", "server": "system"}
    blocked = [*edge.LOCAL_NETWORKS, "::ffff:0:0/96"]
    if bind := runtime.get("egress_ipv4"):
        outbound["inet4_bind_address"] = bind
        resolve["strategy"] = "ipv4_only"
        blocked.append("::/0")
    config = {"log": {"level": "warn" if runtime["log_level"] == "warning" else runtime["log_level"]}, "inbounds": inbounds,
              "outbounds": [outbound], "dns": {"servers": [{"type": "local", "tag": "system"}]},
              "route": {"rules": [resolve, {"ip_cidr": blocked, "action": "reject"},
                                   {"port": 25, "action": "reject"}], "final": "internet"}}
    return json.dumps(config, indent=2) + "\n"


def client_config(runtime: dict, inbound: dict, device: dict) -> dict:
    kind = store.protocol(inbound)
    tls = {"enabled": True, "server_name": runtime["node_host"]}
    if runtime["node_tls_pin"]:
        if runtime.get("node_tls_spki"):
            tls["certificate_public_key_sha256"] = [runtime["node_tls_spki"]]
        else:
            # An older runtime may predate SPKI generation for Xray-only installs.
            tls["certificate"] = Path(runtime["node_tls_cert"]).read_text(encoding="utf-8")
    wire = store.wire_protocol(kind)
    server = {"type": wire, "tag": "edge", "server": runtime["node_host"], "server_port": inbound["port"], "tls": tls}
    if wire in ("vless", "vmess", "tuic"):
        server["uuid"] = device["uuid" if wire == "tuic" else "credential"]
    if wire in ("trojan", "anytls", "tuic"):
        server["password"] = device["credential"]
    if kind in store.WS_PROTOCOLS:
        server["transport"] = {"type": "ws", "path": inbound["path"], "headers": {"Host": runtime["node_host"]}}
        if wire == "vmess":
            # The pinned Xray 26.11.9 + sing-box pair forwards AES-128-GCM;
            # sing-box auto can choose another cipher and fail after the WS handshake.
            server.update(alter_id=0, security="aes-128-gcm")
    if kind == "tuic":
        server.update(congestion_control="cubic", zero_rtt_handshake=False)
        tls["alpn"] = ["h3"]
    return {"inbounds": [{"type": "mixed", "listen": "127.0.0.1", "listen_port": 1080}],
            "outbounds": [server], "dns": {"servers": [{"type": "local", "tag": "system"}]},
            "route": {"final": "edge", "default_domain_resolver": "system"}}
