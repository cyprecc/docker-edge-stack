"""Client exports for a single managed device; never includes server private keys."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from urllib.parse import quote, urlencode

from manager import singbox, store

FORMATS = {
    "link": ("edgestack-node.txt", "下载节点链接"),
    "base64": ("edgestack-base64.txt", "下载 Base64 文本"),
    "mihomo": ("edgestack-provider.yaml", "Mihomo / Clash Verge Provider YAML"),
    "hysteria": ("edgestack-hysteria.yaml", "Hysteria 2 官方客户端配置"),
    "cert": ("edgestack-hysteria.crt", "Hysteria2 服务端证书"),
    "nodecert": ("edgestack-node.crt", "节点 TLS 公共证书"),
    "sslocal": ("edgestack-shadowsocks.json", "shadowsocks-rust 客户端配置"),
    "xray": ("edgestack-xray.json", "Xray 官方客户端配置"),
    "singbox": ("edgestack-sing-box.json", "sing-box 官方客户端配置"),
}


def endpoint(runtime: dict, inbound: dict) -> str:
    host = runtime["node_host"]
    host = f"[{host}]" if ":" in host else host
    return f"{host}:{inbound['port']}"


def password(inbound: dict, device: dict) -> str:
    kind = store.protocol(inbound)
    if kind == "ss2022":
        return f"{inbound['server_key']}:{device['credential']}"
    if kind == "hysteria2":
        return f"{device['id']}:{device['credential']}"
    return device["credential"]


def ss_method(runtime: dict, kind: str) -> str:
    return runtime["ss_method"] if kind == "ss2022" else store.AEAD_METHOD


def shareable(runtime: dict, inbound: dict) -> bool:
    # Generic importers do not consistently preserve Xray's TLS pin fields.
    return store.protocol(inbound) not in (*store.TLS_PROTOCOLS, *store.SING_PROTOCOLS) or not runtime["node_tls_pin"]


def node_uri(runtime: dict, inbound: dict, device: dict) -> str:
    protocol = store.protocol(inbound)
    if not shareable(runtime, inbound):
        raise store.Error("使用自签证书时，请导入带证书固定值的配置文件。", 409)
    label = f"{inbound['name']}-{device['name']}"
    name = quote(label, safe="")
    addr = endpoint(runtime, inbound)
    if protocol in store.SING_PROTOCOLS:
        params = {"sni": runtime["node_host"]}
        credential = quote(device["credential"], safe="")
        if protocol == "tuic":
            params.update(alpn="h3", congestion_control="cubic")
            credential = f"{device['uuid']}:{credential}"
        return f"{protocol}://{credential}@{addr}?{urlencode(params)}#{name}"
    if protocol in store.TLS_PROTOCOLS:
        host = runtime["node_host"]
        if protocol == "trojan":
            return f"trojan://{quote(device['credential'], safe='')}@{addr}?{urlencode({'security': 'tls', 'sni': host, 'type': 'tcp'})}#{name}"
        if protocol in ("vless-ws", "vless-xhttp"):
            network = "xhttp" if protocol == "vless-xhttp" else "ws"
            params = {"encryption": "none", "security": "tls", "sni": host, "type": network,
                      "host": host, "path": inbound["path"]}
            if network == "xhttp":
                params.update(mode="stream-up", alpn="h2")
            return f"vless://{device['credential']}@{addr}?{urlencode(params)}#{name}"
        spec = {"v": "2", "ps": label, "add": host, "port": str(inbound["port"]), "id": device["credential"],
                "aid": "0", "scy": "auto", "net": "ws", "type": "none", "host": host, "path": inbound["path"],
                "tls": "tls", "sni": host}
        return "vmess://" + base64.b64encode(json.dumps(spec, ensure_ascii=False).encode()).decode()
    if protocol == "vless":
        params = urlencode({"encryption": "none", "security": "reality", "sni": runtime["sni"],
                             "fp": "chrome", "pbk": runtime["reality_public"], "sid": inbound["short_id"],
                             "type": "tcp", "flow": "xtls-rprx-vision"})
        return f"vless://{device['credential']}@{addr}?{params}#{name}"
    if protocol in ("ss2022", "ss-aead"):
        method = ss_method(runtime, protocol)
        secret = password(inbound, device)
        # SIP002 encodes userinfo for conventional AEAD but not AEAD-2022.
        user = (f"{method}:{quote(secret, safe='')}" if protocol == "ss2022"
                else base64.urlsafe_b64encode(f"{method}:{secret}".encode()).decode().rstrip("="))
        return f"ss://{user}@{addr}#{name}"
    params = urlencode({"sni": runtime["hy2_sni"], "insecure": "1", "pinSHA256": runtime["hy2_cert_pin"],
                         "obfs": "salamander", "obfs-password": runtime["hy2_obfs_password"]})
    # In the upstream URI format, a self-signed certificate uses a mandatory pin
    # in place of the system trust store. Clients that ignore the pin must not
    # use this URI; use the official client config or tested Mihomo YAML instead.
    return f"hysteria2://{password(inbound, device)}@{addr}/?{params}#{name}"


def provider_node(runtime: dict, inbound: dict, device: dict) -> dict:
    protocol = store.protocol(inbound)
    node = {"name": f"{inbound['name']}-{device['name']}", "server": runtime["node_host"], "port": inbound["port"]}
    if protocol in ("ss2022", "ss-aead"):
        return node | {"type": "ss", "cipher": ss_method(runtime, protocol), "password": password(inbound, device), "udp": True}
    if protocol in store.SING_PROTOCOLS:
        node |= {"type": protocol, "password": device["credential"], "sni": runtime["node_host"],
                 "skip-cert-verify": False, "udp": True}
        if runtime["node_tls_pin"]:
            node["fingerprint"] = runtime["node_tls_pin"]
        if protocol == "tuic":
            node |= {"uuid": device["uuid"], "alpn": ["h3"], "reduce-rtt": False,
                     "congestion-controller": "cubic", "udp-relay-mode": "native"}
        return node
    if protocol in store.TLS_PROTOCOLS:
        wire = store.wire_protocol(protocol)
        node.update({"type": wire, "udp": True, "skip-cert-verify": False})
        if runtime["node_tls_pin"]:
            node["fingerprint"] = runtime["node_tls_pin"]
        if wire == "trojan":
            return node | {"password": device["credential"], "sni": runtime["node_host"]}
        network = "xhttp" if protocol == "vless-xhttp" else "ws"
        node.update({"uuid": device["credential"], "tls": True, "servername": runtime["node_host"], "network": network})
        if network == "xhttp":
            node.update({"alpn": ["h2"], "xhttp-opts": {"path": inbound["path"], "mode": "stream-up"}})
        else:
            node["ws-opts"] = {"path": inbound["path"], "headers": {"Host": runtime["node_host"]}}
        if wire == "vmess":
            node.update({"alterId": 0, "cipher": "auto"})
        return node
    if protocol == "hysteria2":
        return node | {"type": "hysteria2", "password": password(inbound, device), "sni": runtime["hy2_sni"],
                       "fingerprint": runtime["hy2_cert_pin"], "skip-cert-verify": False,
                       "obfs": "salamander", "obfs-password": runtime["hy2_obfs_password"]}
    return node | {"type": "vless", "uuid": device["credential"], "network": "tcp", "udp": True,
                   "tls": True, "flow": "xtls-rprx-vision", "servername": runtime["sni"], "client-fingerprint": "chrome",
                   "reality-opts": {"public-key": runtime["reality_public"], "short-id": inbound["short_id"],
                                    "support-x25519mlkem768": True}}


def available(runtime: dict, inbound: dict) -> tuple[str, ...]:
    protocol = store.protocol(inbound)
    if protocol in ("ss2022", "ss-aead"):
        return ("link", "base64", "mihomo", "sslocal")
    if protocol == "hysteria2":
        return ("link", "mihomo", "hysteria", "cert")
    if protocol in store.SING_PROTOCOLS:
        downloads = ("singbox", "mihomo")
        return ("link", *downloads) if shareable(runtime, inbound) else downloads
    if protocol in store.TLS_PROTOCOLS:
        downloads = ("mihomo", "xray")
        if store.protocol(inbound) != "vless-xhttp":
            downloads += ("singbox",)
        return ("link", *downloads) if shareable(runtime, inbound) else (*downloads, "nodecert")
    return ("link", "base64", "mihomo", "xray")


def xray_client(runtime: dict, inbound: dict, device: dict) -> dict:
    protocol = store.wire_protocol(store.protocol(inbound))
    host, port, credential = runtime["node_host"], inbound["port"], device["credential"]
    if store.protocol(inbound) == "vless":
        return {"log": {"loglevel": "warning"},
                "inbounds": [{"listen": "127.0.0.1", "port": 1080, "protocol": "socks"}],
                "outbounds": [{"protocol": "vless", "settings": {"vnext": [{"address": host, "port": port, "users": [
                    {"id": credential, "encryption": "none", "flow": "xtls-rprx-vision"}]}]},
                    "streamSettings": {"network": "tcp", "security": "reality", "realitySettings": {
                        "serverName": runtime["sni"], "publicKey": runtime["reality_public"],
                        "shortId": inbound["short_id"], "fingerprint": "chrome"}}}]}
    tls = {"serverName": host}
    if runtime["node_tls_pin"]:
        tls["pinnedPeerCertSha256"] = runtime["node_tls_pin"]
    stream = {"network": "tcp", "security": "tls", "tlsSettings": tls}
    if protocol == "trojan":
        settings = {"servers": [{"address": host, "port": port, "password": credential}]}
    else:
        user = {"id": credential, **({"encryption": "none"} if protocol == "vless" else {"security": "auto"})}
        settings = {"vnext": [{"address": host, "port": port, "users": [user]}]}
        if store.protocol(inbound) == "vless-xhttp":
            tls["alpn"] = ["h2"]
            stream |= {"network": "xhttp", "xhttpSettings": {"path": inbound["path"], "mode": "stream-up"}}
        else:
            stream |= {"network": "ws", "wsSettings": {"path": inbound["path"], "host": host}}
    return {"log": {"loglevel": "warning"},
            "inbounds": [{"listen": "127.0.0.1", "port": 1080, "protocol": "socks"}],
            "outbounds": [{"protocol": protocol, "settings": settings, "streamSettings": stream}]}


def export_data(runtime: dict, inbound: dict, device: dict, kind: str) -> str:
    if kind not in available(runtime, inbound):
        raise store.Error("该协议不支持这种导入格式。", 404)
    if kind == "mihomo":
        # JSON flow syntax is valid YAML. A provider adds nodes without overwriting client rules.
        return "proxies:\n  - " + json.dumps(provider_node(runtime, inbound, device), ensure_ascii=False) + "\n"
    if kind == "sslocal":
        return json.dumps({"server": runtime["node_host"], "server_port": inbound["port"],
                           "method": ss_method(runtime, store.protocol(inbound)), "password": password(inbound, device),
                           "local_address": "127.0.0.1", "local_port": 1080, "mode": "tcp_and_udp"}, indent=2) + "\n"
    if kind == "xray":
        return json.dumps(xray_client(runtime, inbound, device), indent=2) + "\n"
    if kind == "singbox":
        return json.dumps(singbox.client_config(runtime, inbound, device), indent=2) + "\n"
    if kind in ("cert", "nodecert"):
        # Public certificates only; never serialize a server config or private key.
        return Path(runtime["cert_path" if kind == "cert" else "node_tls_cert"]).read_text(encoding="utf-8")
    if kind == "hysteria":
        # The official client can perform normal certificate verification with
        # the separately downloaded self-signed certificate as its trust root.
        return json.dumps({"server": endpoint(runtime, inbound), "auth": password(inbound, device),
                           "tls": {"sni": runtime["hy2_sni"], "ca": FORMATS["cert"][0],
                                   "pinSHA256": runtime["hy2_cert_pin"], "insecure": False},
                           "obfs": {"type": "salamander", "salamander": {"password": runtime["hy2_obfs_password"]}},
                           "socks5": {"listen": "127.0.0.1:1080"}}, indent=2) + "\n"
    uri = node_uri(runtime, inbound, device) + "\n"
    if kind == "base64":
        return base64.b64encode(uri.encode()).decode() + "\n"
    return uri
