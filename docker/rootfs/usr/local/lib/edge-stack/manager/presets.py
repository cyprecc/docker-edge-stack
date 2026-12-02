"""Versioned defaults for the bundled cores; no remote policy or target discovery."""
from __future__ import annotations

from manager import store

REVISION = "2026.12"
PREFERRED = {
    "vless": (443, 2443, 8443), "ss2022": (8443, 9443, 10443), "hysteria2": (443, 8443, 9443),
    "trojan": (8443, 9443), "vless-ws": (8443, 9443), "vmess-ws": (8443, 9443), "ss-aead": (8443, 9443),
    "vless-xhttp": (8443, 9443), "anytls": (8443, 9443), "tuic": (8443, 9443),
}


def details(kind: str, runtime: dict) -> str:
    if kind == "vless":
        return f"TCP · Vision · TLS 名称 {runtime['sni']} · 目标 {runtime['reality_dest']} · 独立 Short ID"
    if kind == "hysteria2":
        return f"UDP · QUIC · TLS 名称 {runtime['hy2_sni']} · 独立账号 · 证书固定"
    if kind == "ss2022":
        return "TCP + UDP · 2022-blake3-aes-128-gcm · 独立设备密钥"
    if kind == "ss-aead":
        return "TCP + UDP · chacha20-ietf-poly1305 · 每端口一个设备"
    if kind == "anytls":
        return f"TCP · TLS 1.3 · {runtime['node_host']} · 使用内核内置填充方案"
    if kind == "tuic":
        return f"UDP · QUIC · {runtime['node_host']} · Cubic · 关闭 0-RTT"
    transport = "WebSocket" if kind in store.WS_PROTOCOLS else "XHTTP / HTTP/2" if kind == "vless-xhttp" else "TCP"
    suffix = "；路径不填时由系统生成" if kind in store.PATH_PROTOCOLS else ""
    return f"{transport} · TLS · {runtime['node_host']} · 独立凭据{suffix}"


def recommendations(runtime: dict, state: dict, listening: set[tuple[str, int]]) -> dict:
    occupied = listening | store.reserved_sockets(runtime)
    for item in state["inbounds"]:
        occupied |= store.sockets(store.protocol(item), item["port"])
    result = {}
    for kind in store.available_protocols(runtime):
        port = next((port for port in (*PREFERRED[kind], *range(10500, 10700))
                     if not (store.sockets(kind, port) & occupied)), None)
        result[kind] = (port, details(kind, runtime))
    return result
