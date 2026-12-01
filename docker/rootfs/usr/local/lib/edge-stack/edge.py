#!/usr/bin/env python3
"""EdgeStack bootstrap: secrets, service configs, subscriptions and dashboard.

This file is intentionally self-contained (standard library only).  It is run
inside the container before supervisord starts, and can also be used to rebuild
the static panel without touching the running proxies.
"""
from __future__ import annotations

import base64
import datetime as _dt
import html
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import quote, urlencode

VERSION = "1.0.0"
DATA = Path(os.environ.get("EDGE_DATA_DIR", "/data")).resolve()
TEMPLATE = Path(
    os.environ.get(
        "EDGE_PANEL_TEMPLATE", "/usr/share/edge-stack/panel.template.html"
    )
)

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
USER_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
DEST_RE = re.compile(r"^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+):[0-9]{1,5}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
HEX_RE = re.compile(r"^[0-9a-fA-F]+$")

TRUE_VALUES = {"1", "true", "yes", "on", "y"}


class ConfigError(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[edge-stack] {message}", flush=True)


def env(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip()


def env_bool(name: str, default: bool = False) -> bool:
    value = env(name)
    if not value:
        return default
    return value.lower() in TRUE_VALUES


def env_int(name: str, default: int) -> int:
    value = env(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from exc


def run(cmd: list[str], *, check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(
            cmd,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ConfigError(f"required binary not found: {cmd[0]}") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise ConfigError(f"command failed ({' '.join(cmd)}): {detail}")
    return proc


def atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def write_json(path: Path, obj: object, mode: int = 0o644) -> None:
    atomic_write(path, json.dumps(obj, indent=2, sort_keys=False) + "\n", mode)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"missing file: {path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return value


def parse_port(value: int, name: str) -> int:
    if not 1 <= value <= 65535:
        raise ConfigError(f"{name} must be between 1 and 65535")
    return value


def valid_domain(value: str) -> bool:
    return bool(DOMAIN_RE.fullmatch(value))


def valid_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


DOCUMENTATION_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)


def public_ipv4(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    if ip.version != 4:
        return False
    if any(ip in network for network in DOCUMENTATION_NETWORKS):
        return True
    return ip.is_global and not ip.is_multicast


def split_host_port(value: str) -> tuple[str, int]:
    if not DEST_RE.fullmatch(value):
        raise ConfigError(f"expected HOST:PORT, got {value!r}")
    host, port_s = value.rsplit(":", 1)
    host = host.strip("[]")
    port = int(port_s)
    parse_port(port, "REALITY destination port")
    return host, port


def url_host(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def make_url(scheme: str, host: str, port: int, path: str = "/") -> str:
    default = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = url_host(host) if default else f"{url_host(host)}:{port}"
    if not path.startswith("/"):
        path = "/" + path
    return f"{scheme}://{netloc}{path}"


def detect_public_ip(domain: str) -> str:
    given = env("EDGE_PUBLIC_IP")
    if given:
        if not valid_ip(given):
            raise ConfigError(f"EDGE_PUBLIC_IP is not a valid IP address: {given!r}")
        if not public_ipv4(given):
            raise ConfigError("EDGE_PUBLIC_IP must be a public IPv4 address")
        return given

    if domain:
        try:
            infos = socket.getaddrinfo(
                domain, None, socket.AF_INET, socket.SOCK_STREAM
            )
            for info in infos:
                candidate = info[4][0]
                if not valid_ip(candidate):
                    continue
                ip = ipaddress.ip_address(candidate)
                if not (ip.is_loopback or ip.is_link_local or ip.is_private):
                    return candidate
        except OSError:
            pass

    try:
        proc = subprocess.run(
            ["ip", "-4", "route", "get", "1.1.1.1"],
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
        match = re.search(r"\bsrc\s+(\S+)", proc.stdout or "")
        if match and valid_ip(match.group(1)):
            candidate = match.group(1)
            ip = ipaddress.ip_address(candidate)
            if not (ip.is_loopback or ip.is_link_local or ip.is_private):
                return candidate
    except (OSError, ValueError):
        pass

    try:
        proc = subprocess.run(
            ["hostname", "-I"], text=True, capture_output=True, timeout=5, check=False
        )
        for candidate in (proc.stdout or "").split():
            if not valid_ip(candidate):
                continue
            ip = ipaddress.ip_address(candidate)
            if ip.is_loopback or ip.is_link_local or ip.is_private:
                continue
            return candidate
    except OSError:
        pass

    raise ConfigError(
        "could not detect the public IP; set EDGE_PUBLIC_IP (or pass --ip) "
        "and restart"
    )


def load_secrets() -> dict:
    path = DATA / "secrets.json"
    if path.exists():
        return read_json(path)
    return {}


def save_secrets(value: dict) -> None:
    write_json(DATA / "secrets.json", value, 0o600)


def xray_keys(private_key: str = "") -> tuple[str, str]:
    cmd = ["xray", "x25519"]
    if private_key:
        cmd += ["-i", private_key]
    proc = run(cmd)
    private_match = re.search(r"PrivateKey:\s*(\S+)", proc.stdout)
    public_match = re.search(r"PublicKey\)?:\s*(\S+)", proc.stdout)
    if not public_match:
        # Older/newer builds may use "Public key:" or "Password:".
        public_match = re.search(r"(?:Public key|Password)[^:]*:\s*(\S+)", proc.stdout)
    if private_key:
        if not public_match:
            raise ConfigError("could not derive REALITY public key from private key")
        return private_key, public_match.group(1)
    if not private_match or not public_match:
        raise ConfigError("could not parse `xray x25519` output")
    return private_match.group(1), public_match.group(1)


def caddy_hash(password: str) -> str:
    proc = run(["caddy", "hash-password", "--plaintext", password])
    value = proc.stdout.strip().splitlines()
    if not value or not value[0].startswith("$2"):
        raise ConfigError("could not generate Caddy password hash")
    return value[0]


def ensure_secrets() -> dict:
    stored = load_secrets()
    values = dict(stored)

    overrides = {
        "uuid": env("EDGE_UUID"),
        "reality_private": env("EDGE_REALITY_PRIVATE"),
        "reality_public": env("EDGE_REALITY_PUBLIC"),
        "short_id": env("EDGE_SHORT_ID"),
        "ss_password": env("EDGE_SS_PASSWORD"),
        "hy2_password": env("EDGE_HY2_PASSWORD"),
        "hy2_obfs_password": env("EDGE_HY2_OBFS_PASSWORD"),
        "sub_token": env("EDGE_SUB_TOKEN"),
        "panel_password": env("EDGE_PANEL_PASSWORD"),
    }
    for key, value in overrides.items():
        if value:
            values[key] = value

    if not values.get("uuid"):
        values["uuid"] = str(uuid.uuid4())
    if not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}",
        values["uuid"],
    ):
        raise ConfigError("EDGE_UUID must be a valid UUID (use `xray uuid`)")

    if not values.get("short_id"):
        values["short_id"] = secrets.token_hex(8)
    if not re.fullmatch(r"[0-9a-fA-F]{2,32}", values["short_id"]) or len(values["short_id"]) % 2:
        raise ConfigError("EDGE_SHORT_ID must be 2-32 hex characters with even length")

    public_override = overrides["reality_public"]
    private_key = values.get("reality_private", "")
    if private_key:
        derived_private, derived_public = xray_keys(private_key)
        if public_override and public_override != derived_public:
            raise ConfigError("EDGE_REALITY_PUBLIC does not match EDGE_REALITY_PRIVATE")
        values["reality_private"] = derived_private
        values["reality_public"] = derived_public
    elif public_override:
        raise ConfigError(
            "EDGE_REALITY_PRIVATE is required when EDGE_REALITY_PUBLIC is set"
        )
    else:
        values["reality_private"], values["reality_public"] = xray_keys()

    if not values.get("ss_password"):
        values["ss_password"] = base64.b64encode(os.urandom(16)).decode("ascii")
    try:
        ss_key = base64.b64decode(values["ss_password"], validate=True)
    except Exception as exc:
        raise ConfigError("EDGE_SS_PASSWORD must be valid Base64") from exc
    if len(ss_key) != 16:
        raise ConfigError(
            "EDGE_SS_PASSWORD must decode to 16 bytes for 2022-blake3-aes-128-gcm"
        )
    if not values.get("hy2_password"):
        values["hy2_password"] = secrets.token_hex(24)
    if not values.get("hy2_obfs_password"):
        values["hy2_obfs_password"] = secrets.token_hex(16)
    for key, label in (
        ("hy2_password", "EDGE_HY2_PASSWORD"),
        ("hy2_obfs_password", "EDGE_HY2_OBFS_PASSWORD"),
    ):
        value = str(values[key])
        if not re.fullmatch(r"[A-Za-z0-9._~-]{8,128}", value):
            raise ConfigError(
                f"{label} must be 8-128 characters using A-Z a-z 0-9 . _ ~ -"
            )
        values[key] = value
    if not values.get("sub_token"):
        values["sub_token"] = secrets.token_hex(16)
    if not re.fullmatch(r"[0-9a-fA-F]{16,64}", values["sub_token"]):
        raise ConfigError("EDGE_SUB_TOKEN must be 16-64 hex characters")

    if not values.get("panel_password"):
        values["panel_password"] = secrets.token_hex(12)
    password = str(values["panel_password"])
    if len(password) < 8:
        raise ConfigError("EDGE_PANEL_PASSWORD must be at least 8 characters")
    if "\n" in password or "\r" in password:
        raise ConfigError("EDGE_PANEL_PASSWORD must not contain newlines")
    if "`" in password and "'" in password:
        raise ConfigError(
            "EDGE_PANEL_PASSWORD cannot contain both a backtick and a single quote"
        )

    save_secrets(values)
    return values


def ensure_cert(domain: str, ip: str, sni: str, data: Path) -> tuple[Path, Path]:
    cert = data / "certs" / "hy2.crt"
    key = data / "certs" / "hy2.key"
    names = [name for name in dict.fromkeys([domain, sni]) if name]
    wanted = [f"DNS:{name}" for name in names]
    if ip:
        wanted.append(f"IP:{ip}")

    ok = cert.exists() and key.exists()
    if ok:
        check = run(
            ["openssl", "x509", "-in", str(cert), "-noout", "-checkend", "2592000"],
            check=False,
        )
        ok = check.returncode == 0
    if ok:
        san = run(
            ["openssl", "x509", "-in", str(cert), "-noout", "-ext", "subjectAltName"],
            check=False,
        )
        san_text = san.stdout or ""
        ok = all(entry in san_text for entry in wanted)
    if ok:
        return cert, key

    log("generating the self-signed Hysteria2 certificate")
    cert.parent.mkdir(parents=True, exist_ok=True)
    tmp_key = key.with_name(f".{key.name}.tmp-{os.getpid()}")
    tmp_cert = cert.with_name(f".{cert.name}.tmp-{os.getpid()}")
    run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(tmp_key)])
    args = [
        "openssl",
        "req",
        "-new",
        "-x509",
        "-sha256",
        "-days",
        "3650",
        "-key",
        str(tmp_key),
        "-out",
        str(tmp_cert),
        "-subj",
        "/CN=EdgeStack",
        "-addext",
        "subjectAltName=" + ",".join(wanted),
    ]
    run(args)
    os.chmod(tmp_key, 0o600)
    os.chmod(tmp_cert, 0o644)
    os.replace(tmp_key, key)
    os.replace(tmp_cert, cert)
    return cert, key


def build_config(secrets_value: dict) -> dict:
    domain = env("EDGE_DOMAIN").rstrip(".").lower()
    if domain and not valid_domain(domain):
        raise ConfigError(f"EDGE_DOMAIN is not a valid DNS name: {domain!r}")

    public_ip = detect_public_ip(domain)
    mode = "domain" if domain else "ip"
    public_host = domain or public_ip

    panel_port = parse_port(
        env_int("EDGE_PANEL_PORT", 8443 if domain else 2087), "EDGE_PANEL_PORT"
    )
    vless_port = parse_port(env_int("EDGE_VLESS_PORT", 443), "EDGE_VLESS_PORT")
    hy2_port = parse_port(env_int("EDGE_HY2_PORT", 443), "EDGE_HY2_PORT")
    ss_port = parse_port(
        env_int("EDGE_SS_PORT", 9443 if domain else 8443), "EDGE_SS_PORT"
    )
    caddy_http_port = parse_port(
        env_int("EDGE_CADDY_HTTP_PORT", 80), "EDGE_CADDY_HTTP_PORT"
    )
    nginx_forward = env_bool("EDGE_NGINX_FORWARD", False)
    if domain and nginx_forward and caddy_http_port == 80:
        caddy_http_port = 8080

    if len({panel_port, vless_port, ss_port}) != 3:
        raise ConfigError("panel, VLESS and Shadowsocks TCP ports must be distinct")
    if hy2_port != vless_port and hy2_port in {panel_port, ss_port}:
        raise ConfigError("Hysteria2 UDP port conflicts with a panel/SS port")
    if domain and caddy_http_port in {panel_port, vless_port, ss_port, hy2_port}:
        raise ConfigError("Caddy HTTP/ACME port conflicts with another listener")

    panel_user = env("EDGE_PANEL_USER", "admin")
    if not USER_RE.fullmatch(panel_user):
        raise ConfigError("EDGE_PANEL_USER contains unsupported characters")

    sni = env("EDGE_SNI", "www.quadranet.com").rstrip(".").lower()
    if not valid_domain(sni):
        raise ConfigError("EDGE_SNI must be a DNS name, not an IP address")
    dest = env("EDGE_REALITY_DEST", "www.quadranet.com:443")
    split_host_port(dest)

    hy2_sni = (env("EDGE_HY2_SNI") or domain or sni).rstrip(".").lower()
    if not valid_domain(hy2_sni):
        raise ConfigError("EDGE_HY2_SNI must be a DNS name")

    acme_email = env("EDGE_ACME_EMAIL")
    if acme_email and not EMAIL_RE.fullmatch(acme_email):
        raise ConfigError("EDGE_ACME_EMAIL does not look like an email address")
    acme_ca = env("EDGE_ACME_CA")
    if acme_ca and not re.fullmatch(r"https?://[^\s\"{}]+", acme_ca):
        raise ConfigError("EDGE_ACME_CA must be an http(s) URL without spaces")

    prefix = re.sub(r"[^A-Za-z0-9_.-]", "-", env("EDGE_NODE_PREFIX", "EDGE")) or "EDGE"
    brand = env("EDGE_BRAND", "EDGE")[:24] or "EDGE"
    brand_short = env("EDGE_BRAND_SHORT", brand[:2].upper())[:3] or "ED"
    location = env("EDGE_LOCATION", "SELF-HOSTED")[:40] or "SELF-HOSTED"
    masquerade = env("EDGE_MASQUERADE_URL") or f"https://{sni}/"
    if not re.match(r"^https?://", masquerade):
        raise ConfigError("EDGE_MASQUERADE_URL must be an http(s) URL")

    log_level = env("EDGE_LOG_LEVEL", "warning").lower()
    if log_level not in {"debug", "info", "warning", "error"}:
        raise ConfigError("EDGE_LOG_LEVEL must be debug, info, warning or error")

    panel_scheme = "https" if domain else "http"
    panel_url = make_url(panel_scheme, public_host, panel_port)
    node_host = public_host
    sub_url = make_url(
        panel_scheme, public_host, panel_port, f"/sub/{secrets_value['sub_token']}.txt"
    )
    clash_url = make_url(
        panel_scheme, public_host, panel_port, f"/sub/{secrets_value['sub_token']}.yaml"
    )
    qx_url = make_url(
        panel_scheme, public_host, panel_port, f"/sub/{secrets_value['sub_token']}.qx.txt"
    )

    config = {
        "version": VERSION,
        "mode": mode,
        "domain": domain,
        "public_ip": public_ip,
        "public_host": public_host,
        "node_host": node_host,
        "panel_scheme": panel_scheme,
        "panel_port": panel_port,
        "panel_user": panel_user,
        "panel_url": panel_url,
        "vless_port": vless_port,
        "ss_port": ss_port,
        "hy2_port": hy2_port,
        "caddy_http_port": caddy_http_port,
        "nginx_forward": nginx_forward,
        "sni": sni,
        "reality_dest": dest,
        "hy2_sni": hy2_sni,
        "masquerade_url": masquerade,
        "acme_email": acme_email,
        "acme_ca": acme_ca,
        "node_prefix": prefix,
        "brand": brand,
        "brand_short": brand_short,
        "location": location,
        "log_level": log_level,
        "sub_url": sub_url,
        "clash_url": clash_url,
        "qx_url": qx_url,
        "ss_method": "2022-blake3-aes-128-gcm",
        "generated_at": _dt.datetime.now(_dt.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        ),
    }
    config.update(
        {
            "uuid": secrets_value["uuid"],
            "reality_private": secrets_value["reality_private"],
            "reality_public": secrets_value["reality_public"],
            "short_id": secrets_value["short_id"],
            "ss_password": secrets_value["ss_password"],
            "hy2_password": secrets_value["hy2_password"],
            "hy2_obfs_password": secrets_value["hy2_obfs_password"],
            "sub_token": secrets_value["sub_token"],
            "panel_password": secrets_value["panel_password"],
        }
    )
    return config


def xray_config(c: dict) -> dict:
    return {
        "log": {"loglevel": c["log_level"], "access": "none"},
        "inbounds": [
            {
                "tag": "vless-reality",
                "listen": "0.0.0.0",
                "port": c["vless_port"],
                "protocol": "vless",
                "settings": {
                    "clients": [
                        {
                            "id": c["uuid"],
                            "flow": "xtls-rprx-vision",
                            "email": "edge-vless",
                        }
                    ],
                    "decryption": "none",
                },
                "streamSettings": {
                    "network": "tcp",
                    "security": "reality",
                    "realitySettings": {
                        "show": False,
                        "dest": c["reality_dest"],
                        "xver": 0,
                        "serverNames": [c["sni"]],
                        "privateKey": c["reality_private"],
                        "shortIds": [c["short_id"]],
                    },
                },
                "sniffing": {
                    "enabled": True,
                    "destOverride": ["http", "tls", "quic"],
                    "routeOnly": True,
                },
            }
        ],
        "outbounds": [
            {
                "tag": "direct",
                "protocol": "freedom",
                "settings": {"domainStrategy": "AsIs"},
            },
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            "domainStrategy": "AsIs",
            "rules": [
                {"type": "field", "ip": ["geoip:private"], "outboundTag": "block"},
                {"type": "field", "port": "25", "outboundTag": "block"},
            ],
        },
    }


def shadowsocks_config(c: dict) -> dict:
    return {
        "server": "0.0.0.0",
        "server_port": c["ss_port"],
        "password": c["ss_password"],
        "method": c["ss_method"],
        "mode": "tcp_and_udp",
        "timeout": 300,
        "fast_open": True,
    }


def hysteria_config(c: dict) -> str:
    q = json.dumps
    return (
        f"listen: {q(':' + str(c['hy2_port']))}\n"
        "tls:\n"
        f"  cert: {q(str(DATA / 'certs' / 'hy2.crt'))}\n"
        f"  key: {q(str(DATA / 'certs' / 'hy2.key'))}\n"
        "auth:\n"
        "  type: password\n"
        f"  password: {q(c['hy2_password'])}\n"
        "obfs:\n"
        "  type: salamander\n"
        "  salamander:\n"
        f"    password: {q(c['hy2_obfs_password'])}\n"
        "masquerade:\n"
        "  type: proxy\n"
        "  proxy:\n"
        f"    url: {q(c['masquerade_url'])}\n"
        "    rewriteHost: true\n"
        "    insecure: false\n"
        "quic:\n"
        "  initStreamReceiveWindow: 8388608\n"
        "  maxStreamReceiveWindow: 8388608\n"
        "  initConnReceiveWindow: 20971520\n"
        "  maxConnReceiveWindow: 20971520\n"
    )


def _panel_routes(c: dict, hash_value: str, https: bool) -> str:
    security_headers = """            header {
                X-Content-Type-Options "nosniff"
                X-Frame-Options "DENY"
                Referrer-Policy "no-referrer"
                Permissions-Policy "geolocation=(), microphone=(), camera=()"
                Content-Security-Policy "default-src 'self'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"
                Cache-Control "no-store"
"""
    if https:
        security_headers += '                Strict-Transport-Security "max-age=31536000"\n'
    security_headers += "                -Server\n            }\n"
    return f"""    route {{
        respond /healthz "ok" 200
        handle /sub/* {{
            root * {DATA / 'panel'}
            file_server
            header {{
                X-Content-Type-Options "nosniff"
                Cache-Control "no-store"
                -Server
            }}
        }}
        handle {{
            basic_auth {{
                {c['panel_user']} {hash_value}
            }}
            root * {DATA / 'panel'}
            file_server {{
                hide .*
            }}
{security_headers}        }}
    }}
"""


def caddy_config(c: dict, password_hash: str) -> str:
    storage = DATA / "caddy" / "storage"
    access_log = DATA / "logs" / "access.log"
    lines: list[str] = []
    if c["mode"] == "domain":
        lines.append("{")
        lines.append("\tadmin off")
        lines.append("\tpersist_config off")
        lines.append(f"\tstorage file_system {storage}")
        lines.append(f"\thttp_port {c['caddy_http_port']}")
        if c["acme_email"]:
            lines.append(f"\temail {c['acme_email']}")
        if c["acme_ca"]:
            lines.append(f"\tacme_ca {c['acme_ca']}")
        lines.append("\tlog {")
        lines.append("\t\tlevel INFO")
        lines.append("\t}")
        lines.append("}")
        lines.append("")
        lines.append(f"https://{c['domain']}:{c['panel_port']} {{")
        lines.append("\ttls {")
        lines.append("\t\tissuer acme {")
        lines.append("\t\t\tdisable_tlsalpn_challenge")
        lines.append("\t\t}")
        lines.append("\t}")
        lines.append("\tencode zstd gzip")
        lines.append(_panel_routes(c, password_hash, True).rstrip())
        lines.append("\tlog {")
        lines.append(f"\t\toutput file {access_log} {{")
        lines.append("\t\t\troll_size 10MiB")
        lines.append("\t\t\troll_keep 5")
        lines.append("\t\t}")
        lines.append("\t\tformat json")
        lines.append("\t}")
        lines.append("}")
        return "\n".join(lines) + "\n"

    lines.append("{")
    lines.append("\tadmin off")
    lines.append("\tauto_https off")
    lines.append("\tpersist_config off")
    lines.append(f"\tstorage file_system {storage}")
    lines.append("\tlog {")
    lines.append("\t\tlevel INFO")
    lines.append("\t}")
    lines.append("}")
    lines.append("")
    lines.append(f"http://:{c['panel_port']} {{")
    lines.append("\tencode zstd gzip")
    lines.append(_panel_routes(c, password_hash, False).rstrip())
    lines.append("\tlog {")
    lines.append(f"\t\toutput file {access_log} {{")
    lines.append("\t\t\troll_size 10MiB")
    lines.append("\t\t\troll_keep 5")
    lines.append("\t\t}")
    lines.append("\t\tformat json")
    lines.append("\t}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def validate_configs(c: dict) -> None:
    if env_bool("EDGE_SKIP_VALIDATE", False):
        return
    xray_file = DATA / "xray" / "config.json"
    proc = run(["xray", "run", "-test", "-config", str(xray_file)], check=False)
    if proc.returncode != 0:
        raise ConfigError(f"Xray config validation failed:\n{proc.stdout}\n{proc.stderr}")
    caddy_file = DATA / "caddy" / "Caddyfile"
    proc = run(
        ["caddy", "validate", "--config", str(caddy_file), "--adapter", "caddyfile"],
        check=False,
    )
    if proc.returncode != 0:
        raise ConfigError(f"Caddy config validation failed:\n{proc.stdout}\n{proc.stderr}")


def node_names(c: dict) -> tuple[str, str, str]:
    prefix = c["node_prefix"]
    return f"{prefix}-VLESS", f"{prefix}-SS2022", f"{prefix}-HY2"


def node_uris(c: dict) -> tuple[str, str, str]:
    vless_name, ss_name, hy2_name = node_names(c)
    host = c["node_host"]
    url_host_value = url_host(host)

    vless_uri = (
        f"vless://{c['uuid']}@{url_host_value}:{c['vless_port']}?"
        + urlencode(
            {
                "encryption": "none",
                "security": "reality",
                "sni": c["sni"],
                "fp": "chrome",
                "pbk": c["reality_public"],
                "sid": c["short_id"],
                "type": "tcp",
                "flow": "xtls-rprx-vision",
            }
        )
        + f"#{quote(vless_name, safe='')}"
    )
    ss_userinfo = base64.urlsafe_b64encode(
        f"{c['ss_method']}:{c['ss_password']}".encode()
    ).decode().rstrip("=")
    ss_uri = (
        f"ss://{ss_userinfo}@{url_host_value}:{c['ss_port']}"
        f"#{quote(ss_name, safe='')}"
    )
    hy2_uri = (
        f"hysteria2://{quote(c['hy2_password'], safe='')}@"
        f"{url_host_value}:{c['hy2_port']}?"
        + urlencode(
            {
                "sni": c["hy2_sni"],
                "insecure": "1",
                "obfs": "salamander",
                "obfs-password": c["hy2_obfs_password"],
            }
        )
        + f"#{quote(hy2_name, safe='')}"
    )
    return vless_uri, ss_uri, hy2_uri


def clash_yaml(c: dict) -> str:
    vless_name, ss_name, hy2_name = node_names(c)
    q = lambda value: json.dumps(str(value), ensure_ascii=False)
    return f"""# EdgeStack - generated {c['generated_at']}
mixed-port: 7890
socks-port: 7891
allow-lan: false
mode: rule
log-level: info
ipv6: false
unified-delay: true
tcp-concurrent: true
profile:
  store-selected: true
proxies:
  - name: {q(vless_name)}
    type: vless
    server: {q(c['node_host'])}
    port: {c['vless_port']}
    uuid: {q(c['uuid'])}
    network: tcp
    udp: true
    tls: true
    flow: xtls-rprx-vision
    servername: {q(c['sni'])}
    client-fingerprint: chrome
    reality-opts:
      public-key: {q(c['reality_public'])}
      short-id: {q(c['short_id'])}
  - name: {q(ss_name)}
    type: ss
    server: {q(c['node_host'])}
    port: {c['ss_port']}
    cipher: {q(c['ss_method'])}
    password: {q(c['ss_password'])}
    udp: true
  - name: {q(hy2_name)}
    type: hysteria2
    server: {q(c['node_host'])}
    port: {c['hy2_port']}
    password: {q(c['hy2_password'])}
    sni: {q(c['hy2_sni'])}
    skip-cert-verify: true
    obfs: salamander
    obfs-password: {q(c['hy2_obfs_password'])}
proxy-groups:
  - name: PROXY
    type: select
    proxies:
      - {q(hy2_name)}
      - {q(vless_name)}
      - {q(ss_name)}
      - DIRECT
rules:
  - GEOIP,LAN,DIRECT
  - MATCH,PROXY
"""


def qx_lines(c: dict) -> str:
    vless_name, ss_name, hy2_name = node_names(c)
    return f"""; Quantumult X native server_local lines
; SS2022 requires QX 1.5.1+; VLESS REALITY 1.5.5+; Hysteria2 1.9.0 beta+
; Paste these lines into the [server_local] section.
vless={c['node_host']}:{c['vless_port']}, method=none, password={c['uuid']}, obfs=over-tls, obfs-host={c['sni']}, reality-base64-pubkey={c['reality_public']}, reality-hex-shortid={c['short_id']}, vless-flow=xtls-rprx-vision, udp-relay=true, fast-open=false, tag={vless_name}
shadowsocks={c['node_host']}:{c['ss_port']}, method={c['ss_method']}, password={c['ss_password']}, udp-relay=true, tag={ss_name}
hysteria2={c['node_host']}:{c['hy2_port']}, password={c['hy2_password']}, salamander-password={c['hy2_obfs_password']}, tls-host={c['hy2_sni']}, tls-verification=false, udp-relay=true, tag={hy2_name}
"""


def card(kind: str, name: str, endpoint: str, badge: str, transport: str, meta: list[tuple[str, str]], uri: str, qrfile: str) -> str:
    rows = "".join(
        f"<div><span>{html.escape(label)}</span><strong>{html.escape(value)}</strong></div>"
        for label, value in meta
    )
    return f"""
<article class="card">
  <div class="card-head"><span class="badge {kind}">{badge}</span><span class="transport">{html.escape(transport)}</span></div>
  <h3>{html.escape(name)}</h3>
  <p class="endpoint">{html.escape(endpoint)}</p>
  <div class="meta">{rows}</div>
  <div class="qr-wrap"><img src="qr/{qrfile}" alt="{html.escape(name)} 二维码" loading="lazy"></div>
  <div class="actions">
    <button class="copy" data-copy="{html.escape(uri, quote=True)}">复制链接</button>
    <a class="ghost" href="qr/{qrfile}" download="{qrfile}">下载二维码</a>
  </div>
  <details><summary>查看完整分享链接</summary><code>{html.escape(uri)}</code></details>
</article>"""


def render_panel(c: dict) -> None:
    panel = DATA / "panel"
    qr_dir = panel / "qr"
    sub_dir = panel / "sub"
    links_dir = DATA / "links"
    qr_link_dir = DATA / "qr"
    for directory in (panel, qr_dir, sub_dir, links_dir, qr_link_dir):
        directory.mkdir(parents=True, exist_ok=True)

    vless_uri, ss_uri, hy2_uri = node_uris(c)
    sub_plain = "\n".join((vless_uri, ss_uri, hy2_uri)) + "\n"
    sub_b64 = base64.b64encode(sub_plain.encode()).decode() + "\n"
    token = c["sub_token"]
    keep = {f"{token}.txt", f"{token}.yaml", f"{token}.qx.txt"}
    for old in sub_dir.iterdir():
        if old.is_file() and old.name not in keep:
            old.unlink()
    atomic_write(sub_dir / f"{token}.txt", sub_b64)
    atomic_write(sub_dir / f"{token}.yaml", clash_yaml(c))
    atomic_write(sub_dir / f"{token}.qx.txt", qx_lines(c))
    atomic_write(panel / "robots.txt", "User-agent: *\nDisallow: /\n")
    atomic_write(links_dir / "sub.txt", sub_b64, 0o600)
    atomic_write(links_dir / "sub-plain.txt", sub_plain, 0o600)
    atomic_write(links_dir / "vless.txt", vless_uri + "\n", 0o600)
    atomic_write(links_dir / "ss.txt", ss_uri + "\n", 0o600)
    atomic_write(links_dir / "hy2.txt", hy2_uri + "\n", 0o600)
    atomic_write(links_dir / "all.txt", sub_plain, 0o600)
    atomic_write(links_dir / "clash.yaml", clash_yaml(c), 0o600)
    atomic_write(links_dir / "qx.txt", qx_lines(c), 0o600)

    qr_items = [
        ("vless.png", vless_uri),
        ("ss.png", ss_uri),
        ("hy2.png", hy2_uri),
        ("sub.png", c["sub_url"]),
    ]
    for filename, value in qr_items:
        target = qr_dir / filename
        run(
            [
                "qrencode",
                "-o",
                str(target),
                "-s",
                "8",
                "-m",
                "4",
                "-l",
                "M",
                "-t",
                "PNG",
                value,
            ]
        )
        shutil.copy2(target, qr_link_dir / filename)

    vless_name, ss_name, hy2_name = node_names(c)
    endpoint_host = url_host(c["node_host"])
    cards = "".join(
        [
            card(
                "vless",
                vless_name,
                f"{endpoint_host}:{c['vless_port']}",
                "VLESS",
                "TCP · REALITY",
                [("协议", "VLESS + REALITY"), ("伪装 SNI", c["sni"]), ("流控", "XTLS Vision")],
                vless_uri,
                "vless.png",
            ),
            card(
                "ss",
                ss_name,
                f"{endpoint_host}:{c['ss_port']}",
                "SS2022",
                "TCP + UDP · AEAD",
                [("协议", "Shadowsocks 2022"), ("加密", c["ss_method"]), ("UDP", "已启用")],
                ss_uri,
                "ss.png",
            ),
            card(
                "hy2",
                hy2_name,
                f"{endpoint_host}:{c['hy2_port']}",
                "HYSTERIA2",
                "UDP · QUIC",
                [("协议", "Hysteria2"), ("混淆", "salamander"), ("证书", "自签 · insecure")],
                hy2_uri,
                "hy2.png",
            ),
        ]
    )

    template = TEMPLATE.read_text(encoding="utf-8")
    security_note = (
        "控制台使用 HTTPS + Basic Auth；订阅 token 等同节点密码，请勿转发给他人。"
        if c["mode"] == "domain"
        else "控制台使用 HTTP + Basic Auth；请尽量在可信网络访问，或使用 SSH 隧道。订阅 token 等同节点密码，请勿转发给他人。"
    )
    page = (
        template.replace("{{BRAND}}", html.escape(c["brand"]))
        .replace("{{BRAND_SHORT}}", html.escape(c["brand_short"]))
        .replace("{{LOCATION}}", html.escape(c["location"]))
        .replace("{{PROTOCOLS}}", "3")
        .replace("{{IP}}", html.escape(c["public_host"]))
        .replace("{{SNI}}", html.escape(c["sni"]))
        .replace("{{SUB_URL}}", html.escape(c["sub_url"], quote=True))
        .replace("{{CLASH_URL}}", html.escape(c["clash_url"], quote=True))
        .replace("{{QX_URL}}", html.escape(c["qx_url"], quote=True))
        .replace("{{GENERATED}}", html.escape(c["generated_at"]))
        .replace("{{SECURITY_NOTE}}", html.escape(security_note))
        .replace("{{NODE_CARDS}}", cards)
    )
    atomic_write(panel / "index.html", page)


def runtime_env(c: dict) -> str:
    values = {
        "EDGE_MODE": c["mode"],
        "EDGE_DOMAIN": c["domain"],
        "EDGE_PUBLIC_IP": c["public_ip"],
        "EDGE_PUBLIC_HOST": c["public_host"],
        "EDGE_PANEL_SCHEME": c["panel_scheme"],
        "EDGE_PANEL_PORT": str(c["panel_port"]),
        "EDGE_PANEL_USER": c["panel_user"],
        "EDGE_PANEL_URL": c["panel_url"],
        "EDGE_SUB_URL": c["sub_url"],
        "EDGE_CLASH_URL": c["clash_url"],
        "EDGE_QX_URL": c["qx_url"],
        "EDGE_VLESS_PORT": str(c["vless_port"]),
        "EDGE_SS_PORT": str(c["ss_port"]),
        "EDGE_HY2_PORT": str(c["hy2_port"]),
        "EDGE_CADDY_HTTP_PORT": str(c["caddy_http_port"]),
    }
    return "".join(f"{key}={shlex.quote(value)}\n" for key, value in values.items())


def bootstrap() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA, 0o700)
    for sub in (
        "xray",
        "shadowsocks",
        "hysteria",
        "caddy",
        "caddy/storage",
        "certs",
        "logs",
        "panel",
        "links",
        "qr",
    ):
        path = DATA / sub
        path.mkdir(parents=True, exist_ok=True)
        os.chmod(path, 0o700)

    secrets_value = ensure_secrets()
    c = build_config(secrets_value)
    cert, key = ensure_cert(c["domain"], c["public_ip"], c["hy2_sni"], DATA)
    password_hash = caddy_hash(c["panel_password"])

    write_json(DATA / "xray" / "config.json", xray_config(c), 0o600)
    write_json(DATA / "shadowsocks" / "config.json", shadowsocks_config(c), 0o600)
    atomic_write(DATA / "hysteria" / "config.yaml", hysteria_config(c), 0o600)
    atomic_write(DATA / "caddy" / "Caddyfile", caddy_config(c, password_hash), 0o600)
    run(["caddy", "fmt", "--overwrite", str(DATA / "caddy" / "Caddyfile")])
    atomic_write(DATA / "runtime.env", runtime_env(c), 0o600)

    validate_configs(c)
    render_panel(c)

    # runtime.json is root-only and contains the generated credentials.  It is
    # used by `edge rebuild` and by the operator CLI; it is never served.
    runtime = dict(c)
    runtime["panel_password_hash"] = password_hash
    runtime["cert_path"] = str(cert)
    runtime["key_path"] = str(key)
    write_json(DATA / "runtime.json", runtime, 0o600)

    log(f"ready: mode={c['mode']} panel={c['panel_url']}")
    log(f"nodes: VLESS tcp/{c['vless_port']}  SS2022 tcp+udp/{c['ss_port']}  HY2 udp/{c['hy2_port']}")
    if c["mode"] == "domain":
        log(f"ACME HTTP port: {c['caddy_http_port']} (Nginx forwarding: {c['nginx_forward']})")
    log(f"credentials are stored in {DATA / 'secrets.json'} (mode 0600)")


def rebuild_panel() -> None:
    runtime_file = DATA / "runtime.json"
    if not runtime_file.exists():
        bootstrap()
        return
    c = read_json(runtime_file)
    render_panel(c)
    log(f"panel rebuilt: {c['panel_url']}")


def print_credentials() -> None:
    runtime = read_json(DATA / "runtime.json")
    print(f"panel: {runtime['panel_url']}")
    print(f"user:  {runtime['panel_user']}")
    print(f"pass:  {runtime['panel_password']}")
    print(f"sub:   {runtime['sub_url']}")


def print_info() -> None:
    runtime = read_json(DATA / "runtime.json")
    print(f"EdgeStack {runtime.get('version', VERSION)}")
    print(f"mode:     {runtime['mode']}")
    print(f"panel:    {runtime['panel_url']}")
    print(f"user:     {runtime['panel_user']}")
    print(f"sub:      {runtime['sub_url']}")
    print(f"clash:    {runtime['clash_url']}")
    print(f"qx:       {runtime['qx_url']}")
    print(f"VLESS:    {url_host(runtime['node_host'])}:{runtime['vless_port']}")
    print(f"SS2022:   {url_host(runtime['node_host'])}:{runtime['ss_port']}")
    print(f"HY2:      {url_host(runtime['node_host'])}:{runtime['hy2_port']}")


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else "bootstrap"
    try:
        if command == "bootstrap":
            bootstrap()
        elif command == "panel":
            rebuild_panel()
        elif command == "credentials":
            print_credentials()
        elif command == "info":
            print_info()
        elif command in {"links", "sub"}:
            print((DATA / "links" / ("all.txt" if command == "links" else "sub.txt")).read_text(), end="")
        else:
            print("usage: edge.py {bootstrap|panel|credentials|info|links|sub}", file=sys.stderr)
            return 2
    except ConfigError as exc:
        print(f"[edge-stack] ERROR: {exc}", file=sys.stderr, flush=True)
        return 1
    except Exception as exc:  # keep container logs actionable
        print(f"[edge-stack] ERROR: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
