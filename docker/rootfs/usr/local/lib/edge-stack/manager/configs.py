"""Render the deployed services and the additional managed listeners."""
from __future__ import annotations

import json
import re
from pathlib import Path

import edge
from manager import singbox, store

SUPERVISOR_CONFIG = edge.RUN_DIR / "edge-supervisord.conf"
MANAGED_SUPERVISOR = edge.RUN_DIR / "edge-managed.conf"
HY2_PROGRAM = re.compile(r"hy2-[0-9a-f]{32}")


def name_for_hysteria(inbound: dict) -> str:
    return "hy2-" + inbound["id"]


def render(runtime: dict, state: dict, revoked: set[str], data: Path) -> dict[str, tuple[Path, str]]:
    files = {}
    if "vless" in runtime["protocols"]:
        files["xray"] = (data / "xray/config.json", json.dumps(edge.xray_config(runtime, state, revoked), indent=2) + "\n")
    if "ss2022" in runtime["protocols"]:
        original = edge.shadowsocks_config(runtime)
        managed = []
        for inbound in store.managed_inbounds(runtime, state, "ss2022"):
            users = store.permitted_devices(state, inbound["id"], revoked)
            if users:
                managed.append(original | {"server_port": inbound["port"], "password": inbound["server_key"],
                                           "users": [{"name": user["id"], "password": user["credential"]} for user in users]})
        for inbound in store.managed_inbounds(runtime, state, "ss-aead"):
            # Traditional AEAD has one password per listener. Do not fake
            # per-device revocation by sharing a password across devices.
            for user in store.permitted_devices(state, inbound["id"], revoked):
                managed.append(original | {"server_port": inbound["port"], "method": store.AEAD_METHOD,
                                           "password": user["credential"]})
        config = {"mode": "tcp_and_udp", "fast_open": True, "servers": [original, *managed]} if managed else original
        if bind := runtime.get("egress_ipv4"):
            config["outbound_bind_addr"] = bind
        config["acl"] = str(data / edge.SS_EGRESS_ACL)  # global for both single- and multi-server configs
        files["shadowsocks"] = (data / "shadowsocks/config.json", json.dumps(config, indent=2) + "\n")
    if "hysteria2" in runtime["protocols"]:
        files["hysteria"] = (data / "hysteria/config.yaml", edge.hysteria_config(runtime, data=data))
        for inbound in store.managed_inbounds(runtime, state, "hysteria2"):
            users = store.permitted_devices(state, inbound["id"], revoked)
            if users:
                name = name_for_hysteria(inbound)
                auth = {"type": "userpass", "userpass": {user["id"]: user["credential"] for user in users}}
                config = edge.hysteria_config(runtime, data=data, port=inbound["port"], auth=auth)
                files[name] = (data / "hysteria" / f"{name}.yaml", config)
    if entries := list(singbox.active_inbounds(runtime, state, revoked)):
        files["sing-box"] = (data / "sing-box/config.json", singbox.server_config(runtime, entries))
    return files


def supervisor_programs(files: dict[str, tuple[Path, str]]) -> str:
    # All names and paths are derived from internal identifiers, not form input.
    def program(name, command):
        return f"""[program:{name}]
command={edge.BIN_DIR}/{command}
directory={edge.DATA}
autostart=true
autorestart=true
startsecs=2
startretries=0
stopwaitsecs=5
stopasgroup=true
killasgroup=true
redirect_stderr=true
stdout_logfile={edge.DATA}/logs/{name}.log
stdout_logfile_maxbytes=5MB
stdout_logfile_backups=1

"""
    programs = [program(name, f"hysteria server -c {path} --disable-update-check")
                for name, (path, _) in sorted(files.items()) if HY2_PROGRAM.fullmatch(name)]
    if "sing-box" in files:
        programs.append(program("sing-box", f"sing-box run -c {files['sing-box'][0]}"))
    return "".join(programs)


def program_sockets(runtime: dict, state: dict, revoked: set[str]) -> dict[str, set[tuple[str, int]]]:
    result = {}
    if "vless" in runtime["protocols"]:
        result["xray"] = {("tcp", runtime["vless_port"])}
        for kind in ("vless", *store.TLS_PROTOCOLS):
            for item in store.managed_inbounds(runtime, state, kind):
                if store.permitted_devices(state, item["id"], revoked):
                    result["xray"].add(("tcp", item["port"]))
    if "ss2022" in runtime["protocols"]:
        result["shadowsocks"] = store.sockets("ss2022", runtime["ss_port"])
        for kind in ("ss2022", "ss-aead"):
            for item in store.managed_inbounds(runtime, state, kind):
                if store.permitted_devices(state, item["id"], revoked):
                    result["shadowsocks"].update(store.sockets(kind, item["port"]))
    if "hysteria2" in runtime["protocols"]:
        result["hysteria"] = {("udp", runtime["hy2_port"])}
        for item in store.managed_inbounds(runtime, state, "hysteria2"):
            if store.permitted_devices(state, item["id"], revoked):
                result[name_for_hysteria(item)] = {("udp", item["port"])}
    for item, _ in singbox.active_inbounds(runtime, state, revoked):
        result.setdefault("sing-box", set()).update(store.sockets(store.protocol(item), item["port"]))
    return result
