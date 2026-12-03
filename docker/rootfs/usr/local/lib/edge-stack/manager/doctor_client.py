"""Short-lived, authenticated loopback client using the node's normal trust settings."""
from __future__ import annotations

import json
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import edge
from manager import exports, singbox, store


class ProbeUnavailable(ValueError):
    pass


def selected(runtime: dict, state: dict, revoked: set[str], device_id: str | None, base: str | None) -> tuple[dict, dict]:
    if base:
        if base not in runtime["protocols"]:
            raise ProbeUnavailable("disabled")
        key = {"vless": "uuid", "ss2022": "ss_password", "hysteria2": "hy2_password"}[base]
        node = {"id": "base", "protocol": base, "port": runtime[store.DEPLOYMENT_PORTS[base]],
                "short_id": runtime.get("short_id"), "enabled": True}
        return node, {"id": "base", "credential": runtime[key]}
    device = next((item for item in state["devices"] if item["id"] == device_id), None)
    if device is None:
        raise ProbeUnavailable("unknown-device")
    if device["credential"] in revoked:
        raise ProbeUnavailable("revoked")
    node = next((item for item in store.inbounds_for(runtime, state) if item["id"] == device["inbound"]), None)
    if node is None or not store.inbound_active(runtime, node):
        raise ProbeUnavailable("disabled")
    return node, device


def client(runtime: dict, node: dict, device: dict, port: int, auth: tuple[str, str], work: Path) -> tuple[str, list[str], dict]:
    kind = store.protocol(node)
    user, passwd = auth
    if kind == "vless" or kind in store.TLS_PROTOCOLS:
        client = exports.xray_client(runtime, node, device)
        inbound = client["inbounds"][0]
        inbound.update(port=port, settings={"auth": "password", "accounts": [{"user": user, "pass": passwd}], "udp": False})
        outbound = client["outbounds"][0]
        servers = outbound["settings"].get("vnext") or outbound["settings"]["servers"]
        servers[0]["address"] = "127.0.0.1"  # leave SNI, Host, REALITY and cert pins intact
        return "xray", ["run", "-config"], client
    if kind in store.SING_PROTOCOLS:
        client = singbox.client_config(runtime, node, device)
        client["outbounds"][0]["server"] = "127.0.0.1"
        client["inbounds"][0].update(type="socks", listen_port=port, users=[{"username": user, "password": passwd}])
        return "sing-box", ["run", "-c"], client
    if kind == "hysteria2":
        password = device["credential"] if node["id"] == "base" else exports.password(node, device)
        return "hysteria", ["client", "--disable-update-check", "-c"], {
            "server": f"127.0.0.1:{node['port']}", "auth": password,
            "tls": {"sni": runtime["hy2_sni"], "ca": runtime["cert_path"], "pinSHA256": runtime["hy2_cert_pin"]},
            "obfs": {"type": "salamander", "salamander": {"password": runtime["hy2_obfs_password"]}},
            "socks5": {"listen": f"127.0.0.1:{port}", "username": user, "password": passwd, "disableUDP": True},
        }
    password = device["credential"] if node["id"] == "base" else exports.password(node, device)
    path = work / "local-auth.json"
    edge.write_json(path, {"password": {"users": [{"user_name": user, "password": passwd}]}}, 0o600)
    return "sslocal", ["-c"], {
        "servers": [{"server": "127.0.0.1", "server_port": node["port"], "password": password,
                     "method": exports.ss_method(runtime, kind)}],
        "locals": [{"local_address": "127.0.0.1", "local_port": port, "protocol": "socks",
                    "mode": "tcp_only", "socks5_auth_config_path": str(path)}],
    }


def auth_ready(port: int, credentials: tuple[str, str]) -> bool:
    # Verify the random local account, not just an open port (unrelated listener or race).
    def read_exact(conn: socket.socket, size: int) -> bytes:
        result = bytearray()
        while len(result) < size:
            chunk = conn.recv(size - len(result))
            if not chunk:
                break
            result += chunk
        return bytes(result)

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3) as conn:
            conn.sendall(b"\x05\x01\x02")
            if read_exact(conn, 2) != b"\x05\x02":
                return False
            user, password = (value.encode("ascii") for value in credentials)
            conn.sendall(bytes((1, len(user))) + user + bytes((len(password),)) + password)
            return read_exact(conn, 2) == b"\x01\x00"
    except OSError:
        return False


def probe(runtime: dict, node: dict, device: dict) -> dict:
    from manager.doctor import survey

    description = {"protocol": store.protocol(node), "port": node["port"]}
    with tempfile.TemporaryDirectory(prefix="edge-doctor-") as tmp:
        cwd = Path(tmp)
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        auth = (secrets.token_hex(12), secrets.token_hex(24))
        tool, args, config = client(runtime, node, device, port, auth, cwd)
        path = cwd / "client.json"
        edge.write_json(path, config, 0o600)
        try:
            worker = subprocess.Popen([str(edge.BIN_DIR / tool), *args, str(path)], cwd=cwd,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return description | {"state": "client-unavailable", "client": tool}
        try:
            until = time.monotonic() + 4
            while time.monotonic() < until and worker.poll() is None:
                if auth_ready(port, auth):
                    result = survey(port, auth)
                    return description | result | {"client": tool, "local_client": "authenticated",
                                                   "node_handshake": "confirmed-by-forwarding" if result["state"] == "forwarded" else "not-confirmed"}
                time.sleep(0.08)
            return description | {"state": "client-not-ready", "client": tool}
        finally:
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()
