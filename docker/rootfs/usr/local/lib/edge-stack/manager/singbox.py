"""Shared sing-box server and portable client exports (no network at render time)."""
from __future__ import annotations

import json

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
    config = {"log": {"level": "warn" if runtime["log_level"] == "warning" else runtime["log_level"]}, "inbounds": inbounds,
              "outbounds": [{"type": "direct", "tag": "internet"}],
              "dns": {"servers": [{"type": "local", "tag": "system"}]},
              "route": {"rules": [{"action": "resolve", "server": "system"},
                                   {"ip_cidr": [*edge.LOCAL_NETWORKS, "::ffff:0:0/96"], "action": "reject"},
                                   {"port": 25, "action": "reject"}], "final": "internet"}}
    return json.dumps(config, indent=2) + "\n"


def client_config(runtime: dict, inbound: dict, device: dict) -> dict:
    kind = store.protocol(inbound)
    tls = {"enabled": True, "server_name": runtime["node_host"]}
    if runtime["node_tls_pin"]:
        tls["certificate_public_key_sha256"] = [runtime["node_tls_spki"]]
    server = {"type": kind, "tag": "edge", "server": runtime["node_host"], "server_port": inbound["port"],
              "password": device["credential"], "tls": tls}
    if kind == "tuic":
        server.update(uuid=device["uuid"], congestion_control="cubic", zero_rtt_handshake=False)
        tls["alpn"] = ["h3"]
    return {"inbounds": [{"type": "mixed", "listen": "127.0.0.1", "listen_port": 1080}],
            "outbounds": [server], "route": {"final": "edge"}}
