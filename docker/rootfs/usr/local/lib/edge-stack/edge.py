#!/usr/bin/env python3
"""EdgeStack bootstrap: secrets, service configs, subscriptions and dashboard.

This standard-library entry point runs before supervisord starts. It can also
rebuild the static exports without touching the running proxies.
"""
from __future__ import annotations

import base64
import datetime as _dt
import hashlib
import html
import ipaddress
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import time
import uuid
from itertools import chain
from pathlib import Path
from urllib.parse import quote, urlencode

VERSION = "2.3.0"
DATA = Path(os.environ.get("EDGE_DATA_DIR", "/data")).resolve()
# Docker keeps its original locations; native installs use dedicated package, state
# and socket directories rather than writing to the host's /data or /run.
RUN_DIR = Path(os.environ.get("EDGE_RUN_DIR", "/run"))
BIN_DIR = Path(os.environ.get("EDGE_BIN_DIR", "/usr/local/bin"))
LIB_DIR = Path(__file__).resolve().parent
MANAGER_SOCKET = RUN_DIR / "edge-manager/http.sock"
DEFAULT_PANEL_PATH = "mytw"
PANEL_PATH_FILE = "panel-path.txt"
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
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`|~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$")
HEX_RE = re.compile(r"^[0-9a-fA-F]+$")

TRUE_VALUES = {"1", "true", "yes", "on", "y"}
PROTOCOL_SERVICES = {"vless": "xray", "ss2022": "shadowsocks", "hysteria2": "hysteria"}
PROTOCOLS = (*PROTOCOL_SERVICES, "singbox")
# Client egress on the VPS host network. Xray Freedom already applies its
# built-in private/reserved-IP policy; the other proxy cores need ACLs.
LOCAL_NETWORKS = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "240.0.0.0/4",
    "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8",
)
SS_EGRESS_ACL = Path("shadowsocks/egress.acl")
NODE_META = {
    "vless": ("VLESS", "vless"),
    "ss2022": ("SS2022", "ss"),
    "hysteria2": ("HY2", "hy2"),
}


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
        # Some commands receive credentials. Do not include their arguments in logs.
        raise ConfigError(f"command failed ({cmd[0]}): {detail}")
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


def validate_panel_path(value: str) -> str:
    slug = value.strip().removeprefix("/").removesuffix("/").lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", slug):
        raise ConfigError("后台后缀须为 1–48 个字母、数字、连字符或下划线，且以字母或数字开头。")
    if slug in {"manage", "healthz", "qr", "sub"}:
        raise ConfigError("这是保留路径，请换一个后台后缀。")
    return slug


def panel_prefix(data: Path | None = None) -> str:
    path = (DATA if data is None else data) / PANEL_PATH_FILE
    try:
        slug = validate_panel_path(path.read_text(encoding="ascii"))
    except FileNotFoundError:
        slug = DEFAULT_PANEL_PATH
    return f"/{slug}/"


def console_url(c: dict, data: Path | None = None) -> str:
    return c["panel_url"] + (panel_prefix(data).lstrip("/") if management_enabled(c) else "")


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
                if public_ipv4(candidate):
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
        if match and public_ipv4(match.group(1)):
            return match.group(1)
    except (OSError, subprocess.TimeoutExpired):
        pass

    # Alpine's BusyBox hostname does not have the GNU -I option.
    try:
        proc = subprocess.run(
            ["ip", "-o", "-4", "addr", "show", "scope", "global"],
            text=True, capture_output=True, timeout=5, check=False,
        )
        for candidate in re.findall(r"\binet\s+([0-9.]+)/", proc.stdout):
            if public_ipv4(candidate):
                return candidate
    except (OSError, subprocess.TimeoutExpired):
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
    proc = subprocess.run(
        ["caddy", "hash-password"], input=password + "\n", text=True,
        capture_output=True, timeout=15, check=False,
    )
    value = proc.stdout.strip().splitlines()
    if proc.returncode != 0 or not value or not value[0].startswith("$2"):
        raise ConfigError("could not generate Caddy password hash (check password length)")
    return value[0]


def ensure_secrets(protocols: list[str], *, legacy: bool = False) -> dict:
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
    }
    for key, value in overrides.items():
        if value:
            values[key] = value

    if "vless" in protocols:
        ensure_vless_secrets(values, overrides["reality_public"])
    if "ss2022" in protocols:
        ensure_ss_secret(values)
    if "hysteria2" in protocols:
        ensure_hysteria_secrets(values)

    if not values.get("sub_token"):
        values["sub_token"] = secrets.token_hex(16)
    if not re.fullmatch(r"[0-9a-fA-F]{16,64}", values["sub_token"]):
        raise ConfigError("EDGE_SUB_TOKEN must be 16-64 hex characters")

    if legacy:
        password = env("EDGE_PANEL_PASSWORD") or values.get("panel_password") or secrets.token_hex(12)
        if "\n" in password or "\r" in password:
            raise ConfigError("legacy panel password must not contain newlines")
        values["panel_password"] = password
    else:
        values.pop("panel_password", None)

    save_secrets(values)
    return values


def ensure_vless_secrets(values: dict, public_override: str) -> None:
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


def ensure_ss_secret(values: dict) -> None:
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


def ensure_hysteria_secrets(values: dict) -> None:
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


def ensure_cert(domain: str, ip: str, sni: str, data: Path, *, name: str = "hy2") -> tuple[Path, Path]:
    cert = data / "certs" / f"{name}.crt"
    key = data / "certs" / f"{name}.key"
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
        # OpenSSL writes "IP Address:<value>" even though req accepts
        # "IP:<value>". Compare whole SAN entries so unchanged deployments
        # reuse the existing certificate instead of regenerating it.
        entries = {
            re.sub(r"^IP Address:\s*", "IP:", entry.strip())
            for line in san.stdout.splitlines()[1:]
            for entry in line.split(",")
        }
        ok = san.returncode == 0 and set(wanted).issubset(entries)
    if ok:
        return cert, key

    log(f"generating the self-signed {name} certificate")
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


def panel_access() -> str:
    value = env("EDGE_PANEL_ACCESS")
    runtime_file = DATA / "runtime.json"
    if not value and runtime_file.exists():
        # An installed pre-policy stack already has a public panel and URLs.
        value = read_json(runtime_file).get("panel_access", "legacy")
    if not value:
        return "private"
    if value not in ("private", "direct", "public", "legacy"):
        raise ConfigError("EDGE_PANEL_ACCESS must be private, direct, public or legacy")
    return value


def parse_protocols(selected: str | list) -> list[str]:
    if selected == "all":
        return list(PROTOCOLS)
    if isinstance(selected, str):
        selected = [part.strip() for part in selected.split(",")]
    if (
        not isinstance(selected, list) or not selected
        or any(name not in PROTOCOLS for name in selected)
        or len(set(selected)) != len(selected)
    ):
        raise ConfigError("EDGE_PROTOCOLS must be a comma-separated selection of vless,ss2022,hysteria2,singbox, or all")
    return [name for name in PROTOCOLS if name in selected]


def enabled_protocols() -> list[str]:
    value = env("EDGE_PROTOCOLS")
    if value:
        return parse_protocols(value)
    runtime = DATA / "runtime.json"
    return parse_protocols(read_json(runtime).get("protocols", list(PROTOCOL_SERVICES))) if runtime.exists() else ["vless"]


def upgrade_settings(additions: str, panel_port: str = "") -> dict:
    """Extend the running selection, allocating only new default listeners."""
    from manager import configs, store
    from manager.service import check_available, listeners

    current = read_json(DATA / "runtime.json")
    current["protocols"] = existing = parse_protocols(current.get("protocols", list(PROTOCOL_SERVICES)))
    extra = [name for name in parse_protocols(additions) if name not in existing] if additions else []
    candidate = current | {"protocols": parse_protocols(existing + extra)}
    if panel_port:
        if current.get("panel_access") not in ("public", "direct"):
            raise ConfigError("--upgrade --panel-port is for an existing direct or public panel; it does not change panel access mode")
        if not re.fullmatch(r"[0-9]{1,5}", panel_port):
            raise ConfigError("panel port must be a decimal number")
        candidate["panel_port"] = parse_port(int(panel_port), "EDGE_PANEL_PORT")
    move = candidate["panel_port"] != current["panel_port"]
    if extra or move:
        state, revoked = store.existing_state(DATA / store.FILENAME)
        available = store.available_protocols(candidate)
        occupied = store.reserved_sockets(current) | listeners()
        if move:
            new_panel = ("tcp", candidate["panel_port"])
            if new_panel in occupied:
                raise ConfigError(f"panel TCP {new_panel[1]} is already in use; existing listeners were not changed")
            occupied.add(new_panel)
        for item in state["inbounds"]:
            if (kind := store.protocol(item)) in available:
                occupied |= store.sockets(kind, item["port"])
        for kind, field in store.DEPLOYMENT_PORTS.items():
            if kind not in extra:
                continue
            preferred = candidate[field]
            for port in chain((preferred,), range(max(1024, preferred + 1), 65536), range(1024, preferred)):
                sockets = store.sockets(kind, port)
                if not (sockets & occupied):
                    occupied |= sockets
                    candidate[field] = port
                    if port != preferred:
                        print(f"{kind}: selected {port} because {preferred} is already in use", file=sys.stderr)
                    break
            else:
                raise ConfigError(f"no free port for {kind}")
        store.validate_ports(candidate, state)
        check_available(configs.program_sockets(current, state, revoked), configs.program_sockets(candidate, state, revoked))
    return candidate


def resolve_settings(protocols: list[str] | None = None) -> dict:
    from manager import egress

    if protocols is None:
        protocols = enabled_protocols()
    # A domain bound later through the console lives in runtime.json; the
    # environment only wins while it is explicitly set (e.g. --domain install).
    runtime_file = DATA / "runtime.json"
    previous = read_json(runtime_file) if runtime_file.exists() else {}
    domain = env("EDGE_DOMAIN").rstrip(".").lower() or str(previous.get("domain", "")).rstrip(".").lower()
    if domain and not valid_domain(domain):
        raise ConfigError(f"EDGE_DOMAIN is not a valid DNS name: {domain!r}")

    public_ip = detect_public_ip(domain)
    mode = "domain" if domain else "ip"
    public_host = domain or public_ip

    access = panel_access()
    legacy = access == "legacy"
    direct = access == "direct"
    public = access == "public" or (direct and bool(domain))
    panel_allow = []
    if direct:
        try:
            panel_allow = [str(ipaddress.ip_network(value.strip(), strict=False))
                           for value in env("EDGE_PANEL_ALLOW").split(",") if value.strip()]
        except ValueError as exc:
            raise ConfigError("EDGE_PANEL_ALLOW must contain trusted IP addresses or CIDRs") from exc
        if not panel_allow or any(ipaddress.ip_network(value).prefixlen == 0 for value in panel_allow):
            raise ConfigError("direct panel access requires EDGE_PANEL_ALLOW with trusted management IPs")
    default_port = (443 if domain and access in ("public", "direct") else
                    17890 if access == "public" else 8443 if domain and legacy else 2087)
    if access == previous.get("panel_access", "legacy"):
        default_port = previous.get("panel_port", default_port)
    panel_port = parse_port(env_int("EDGE_PANEL_PORT", default_port), "EDGE_PANEL_PORT")
    # Only fresh domain HTTPS panels choose a different node default.
    vless_default = 2443 if panel_port == 443 and domain and access in ("public", "direct") else 443
    vless_port = parse_port(env_int("EDGE_VLESS_PORT", previous.get("vless_port", vless_default)), "EDGE_VLESS_PORT")
    hy2_port = parse_port(env_int("EDGE_HY2_PORT", previous.get("hy2_port", 443)), "EDGE_HY2_PORT")
    ss_port = parse_port(
        env_int("EDGE_SS_PORT", previous.get("ss_port", 9443 if domain else 8443)), "EDGE_SS_PORT"
    )
    subscription_port = env_int("EDGE_SUBSCRIPTION_PORT", 0)
    if subscription_port:
        parse_port(subscription_port, "EDGE_SUBSCRIPTION_PORT")
        if access != "private" or not domain:
            raise ConfigError("a separate HTTPS subscription requires private panel mode and EDGE_DOMAIN")

    acme_enabled = bool(domain and (legacy or public or subscription_port))
    nginx_forward = acme_enabled and env_bool("EDGE_NGINX_FORWARD", False)
    caddy_http_port = 0
    if acme_enabled:
        caddy_http_port = parse_port(
            env_int("EDGE_CADDY_HTTP_PORT", 8080 if nginx_forward else 80),
            "EDGE_CADDY_HTTP_PORT",
        )
        if nginx_forward and caddy_http_port == 80:
            # Older .env files use 80 as the unset/default value.
            caddy_http_port = 8080

    tcp = [panel_port]
    udp = []
    if "vless" in protocols:
        tcp.append(vless_port)
    if "ss2022" in protocols:
        tcp.append(ss_port)
        udp.append(ss_port)
    if "hysteria2" in protocols:
        udp.append(hy2_port)
    if subscription_port:
        tcp.append(subscription_port)
    if acme_enabled:
        tcp.append(caddy_http_port)
    for ports, transport in ((tcp, "TCP"), (udp, "UDP")):
        if len(ports) != len(set(ports)):
            raise ConfigError(f"two enabled listeners use the same {transport} port; keep existing node ports and use an unused panel port or HTTPS frontend")

    panel_user = env("EDGE_PANEL_USER", "admin")
    if not USER_RE.fullmatch(panel_user):
        raise ConfigError("EDGE_PANEL_USER contains unsupported characters")

    sni = env("EDGE_SNI", "www.quadranet.com").rstrip(".").lower()
    dest = env("EDGE_REALITY_DEST") or f"{sni}:443"
    if "vless" in protocols:
        if not valid_domain(sni):
            raise ConfigError("EDGE_SNI must be a DNS name, not an IP address")
        split_host_port(dest)

    hy2_sni = (env("EDGE_HY2_SNI") or domain or sni).rstrip(".").lower()
    if "hysteria2" in protocols and not valid_domain(hy2_sni):
        raise ConfigError("EDGE_HY2_SNI must be a DNS name")

    acme_email = env("EDGE_ACME_EMAIL")
    if acme_email and not EMAIL_RE.fullmatch(acme_email):
        raise ConfigError("EDGE_ACME_EMAIL does not look like an email address")
    acme_ca = env("EDGE_ACME_CA")
    if acme_ca and not re.fullmatch(r"https?://[^\s\"{}\\]+", acme_ca):
        raise ConfigError("EDGE_ACME_CA must be an http(s) URL without spaces")

    prefix = re.sub(r"[^A-Za-z0-9_.-]", "-", env("EDGE_NODE_PREFIX", "EDGE")) or "EDGE"
    brand = env("EDGE_BRAND", "EDGE")[:24] or "EDGE"
    brand_short = env("EDGE_BRAND_SHORT", brand[:2].upper())[:3] or "ED"
    location = env("EDGE_LOCATION", "SELF-HOSTED")[:40] or "SELF-HOSTED"
    masquerade = env("EDGE_MASQUERADE_URL")
    if "hysteria2" in protocols and masquerade and not re.match(r"^https?://", masquerade):
        raise ConfigError("EDGE_MASQUERADE_URL must be an http(s) URL")

    log_level = env("EDGE_LOG_LEVEL", "warning").lower()
    if log_level not in {"debug", "info", "warning", "error"}:
        raise ConfigError("EDGE_LOG_LEVEL must be debug, info, warning or error")

    if legacy:
        panel_scheme = "https" if domain else "http"
    elif public:
        panel_scheme = "https"
    else:
        panel_scheme = "http"
    panel_host = public_host if access != "private" else "127.0.0.1"
    panel_url = make_url(panel_scheme, panel_host, panel_port)
    sub_host, sub_scheme, sub_port = panel_host, panel_scheme, panel_port
    if subscription_port:
        sub_host, sub_scheme, sub_port = domain, "https", subscription_port
    return {
        "version": VERSION,
        "mode": mode,
        "protocols": protocols,
        "domain": domain,
        "public_ip": public_ip,
        "public_host": public_host,
        "node_host": public_host,
        "egress_ipv4": egress.settings(),
        "panel_access": access,
        "panel_scheme": panel_scheme,
        "panel_host": panel_host,
        "panel_port": panel_port,
        "panel_user": panel_user,
        "panel_url": panel_url,
        "panel_allow": panel_allow,
        "subscription_port": subscription_port,
        "public_subscription": legacy or bool(subscription_port),
        "acme_enabled": acme_enabled,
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
        "subscription_base": (sub_scheme, sub_host, sub_port),
        "ss_method": "2022-blake3-aes-128-gcm",
        "generated_at": _dt.datetime.now(_dt.timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        ),
    }


def build_config(secrets_value: dict, protocols: list[str] | None = None) -> dict:
    config = resolve_settings(protocols)
    scheme, host, port = config.pop("subscription_base")
    path = f"/sub/{secrets_value['sub_token']}"
    for key, suffix in (("sub_url", ".txt"), ("clash_url", ".yaml"), ("qx_url", ".qx.txt")):
        config[key] = make_url(scheme, host, port, path + suffix)
    protocols = config["protocols"]
    keys = ["sub_token"]
    if config["panel_access"] == "legacy" and "panel_password" in secrets_value:
        keys.append("panel_password")
    if "vless" in protocols:
        keys.extend(("uuid", "reality_private", "reality_public", "short_id"))
    if "ss2022" in protocols:
        keys.append("ss_password")
    if "hysteria2" in protocols:
        keys.extend(("hy2_password", "hy2_obfs_password"))
    config.update({key: secrets_value[key] for key in keys})
    return config


def configure_node_tls(c: dict, data: Path) -> None:
    # The optional mounted pair is for the advertised node address, not Caddy.
    cert, key = data / "tls/fullchain.pem", data / "tls/privkey.pem"
    if cert.exists() or key.exists():
        if not cert.is_file() or not key.is_file():
            raise ConfigError("install both /data/tls/fullchain.pem and /data/tls/privkey.pem, or remove both")
        name = c["node_host"]
        check_flag = "-checkhost" if c["domain"] else "-checkip"
        check = run(["openssl", "x509", "-in", str(cert), "-noout", check_flag, name], check=False)
        if check.returncode or "does match certificate" not in check.stdout:
            raise ConfigError("the mounted TLS certificate does not match the advertised node address")
        if run(["openssl", "x509", "-in", str(cert), "-noout", "-checkend", "0"], check=False).returncode:
            raise ConfigError("the mounted TLS certificate has expired")
        public = run(["openssl", "x509", "-in", str(cert), "-noout", "-pubkey"]).stdout
        key_public = run(["openssl", "pkey", "-in", str(key), "-passin", "pass:", "-pubout"]).stdout
        if public != key_public:
            raise ConfigError("the mounted TLS certificate and private key do not match")
        c["node_tls_pin"] = ""
    else:
        cert, key = ensure_cert(c["domain"], c["public_ip"], "", data, name="node")
        c["node_tls_pin"] = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    c["node_tls_cert"], c["node_tls_key"] = str(cert), str(key)
    if c["node_tls_pin"]:
        public = run(["openssl", "x509", "-in", str(cert), "-noout", "-pubkey"]).stdout
        body = "".join(line for line in public.splitlines() if not line.startswith("-----"))
        c["node_tls_spki"] = base64.b64encode(hashlib.sha256(base64.b64decode(body)).digest()).decode()


def install_preflight() -> None:
    from manager.service import listeners
    from manager import store

    c = resolve_settings()
    if not management_enabled(c) and not (DATA / "runtime.json").exists():
        raise ConfigError("legacy is available only to preserve a previous deployment")
    state, _ = store.existing_state(DATA / store.FILENAME)
    store.validate_ports(c, state)
    managed = {address for item in state["inbounds"] if store.inbound_active(c, item)
               for address in store.sockets(store.protocol(item), item["port"])}
    ports = store.reserved_sockets(c) | managed
    for transport, port in sorted(ports & listeners()):
        raise ConfigError(f"{transport.upper()} {port} is already listening on this VPS; choose another port")
    if c["domain"]:
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo(c["domain"], None, socket.AF_INET, socket.SOCK_STREAM)}
        except OSError as exc:
            raise ConfigError("the deployment domain needs an IPv4 DNS record") from exc
        if c["public_ip"] not in addresses:
            raise ConfigError("the domain's A record does not include the chosen public IPv4")
    # In private mode the panel is loopback-only and needs no firewall rule;
    # public and legacy panels do, so they stay in the printed hints.
    hidden = {("tcp", c["panel_port"])} if c["panel_access"] == "private" else set()
    for transport, port in sorted(ports - hidden):
        print(f"Allow {transport.upper()} {port} in your cloud firewall if needed.")


def bind_domain(raw: str) -> None:
    """Bind a DNS name to an installed stack. Prints the daemons the caller
    must restart; restarting Caddy here would cut the console response that
    is still being written through it."""
    domain = raw.strip().rstrip(".").lower()
    if not valid_domain(domain):
        raise ConfigError(f"EDGE_DOMAIN is not a valid DNS name: {raw!r}")
    from manager import store

    current_ip = detect_public_ip("")
    try:
        addresses = {
            info[4][0]
            for info in socket.getaddrinfo(domain, None, socket.AF_INET, socket.SOCK_STREAM)
        }
    except OSError as exc:
        raise ConfigError(
            f"{domain} 还没有解析出 A 记录。请先在域名服务商把 A 记录指向本机 IP {current_ip}，等解析生效后再绑定。"
        ) from exc
    if current_ip not in addresses:
        found = ", ".join(sorted(addresses)) or "未知地址"
        raise ConfigError(
            f"{domain} 目前解析到 {found}，不是本机 IP {current_ip}。请先把 A 记录改到本机 IP，等解析生效后再绑定。"
        )

    runtime_file = DATA / "runtime.json"
    if not runtime_file.exists():
        raise ConfigError("run the installer first; there is no deployed stack to bind")
    previous = read_json(runtime_file)
    if previous.get("domain") == domain:
        log(f"domain already bound: {domain}")
        return
    # runtime.json governs the domain from here on, so the console value
    # survives container restarts for stacks installed without --domain.
    os.environ.pop("EDGE_DOMAIN", None)
    previous["domain"] = domain
    write_json(runtime_file, previous, 0o600)
    bootstrap()
    c = read_json(runtime_file)

    state, revoked = store.existing_state(DATA / store.FILENAME)
    daemons = ["caddy"]
    if "singbox" in c["protocols"] and any(
        store.inbound_active(c, item) and store.protocol(item) in store.SING_PROTOCOLS
        and store.permitted_devices(state, item["id"], revoked) for item in state["inbounds"]
    ):
        daemons.append("sing-box")
    if "hysteria2" in c["protocols"]:
        daemons.append("hysteria")
    for item in state["inbounds"]:
        if (
            store.protocol(item) in store.TLS_PROTOCOLS
            and store.inbound_active(c, item)
            and store.permitted_devices(state, item["id"], revoked)
        ):
            daemons.append("xray")
            break
    # The caller restarts only these daemons, after its response is written.
    # bootstrap logs also go to stdout, so mark the machine-readable line.
    print(f"RESTART: {' '.join(daemons)}")
    log(f"domain bound: {domain}; panel={c['panel_url']}")


def xray_config(c: dict, state: dict | None = None, revoked: set[str] | None = None) -> dict:
    direct = {"tag": "direct", "protocol": "freedom", "settings": {"domainStrategy": "AsIs"}}
    blocked = ["geoip:private"]
    if bind := c.get("egress_ipv4"):
        direct["sendThrough"] = bind
        direct["settings"]["domainStrategy"] = "ForceIPv4"
        blocked.append("::/0")
    inbounds = [vless_inbound(c, "vless-reality", c["vless_port"], c["short_id"],
                              [vless_client(c["uuid"], "edge-vless")])]
    if state is not None:
        from manager import store

        for item in store.inbounds_for(c, state):
            kind = store.protocol(item)
            if kind not in ("vless", *store.TLS_PROTOCOLS) or not item["enabled"]:
                continue
            users = store.permitted_devices(state, item["id"], revoked or set())
            if kind in store.TLS_PROTOCOLS:
                if users:
                    inbounds.append(tls_inbound(c, item, users))
            else:
                clients = [vless_client(device["credential"], device["id"]) for device in users]
                if item["id"] == store.DEFAULT_INBOUND:
                    inbounds[0]["settings"]["clients"].extend(clients)
                elif clients:
                    inbounds.append(vless_inbound(c, "managed-" + item["id"], item["port"], item["short_id"], clients))
    return {
        "log": {"loglevel": c["log_level"], "access": "none"},
        "inbounds": inbounds,
        "outbounds": [
            direct,
            {"tag": "block", "protocol": "blackhole"},
        ],
        "routing": {
            "domainStrategy": "AsIs",
            "rules": [
                {"type": "field", "ip": blocked, "outboundTag": "block"},
                {"type": "field", "port": "25", "outboundTag": "block"},
            ],
        },
    }


def vless_client(credential: str, label: str) -> dict:
    return {"id": credential, "flow": "xtls-rprx-vision", "email": label}


def vless_inbound(c: dict, tag: str, port: int, short_id: str, clients: list[dict]) -> dict:
    return {
        "tag": tag,
        "listen": "0.0.0.0",
        "port": port,
        "protocol": "vless",
        "settings": {"clients": clients, "decryption": "none"},
        "streamSettings": {
            "network": "tcp",
            "security": "reality",
            "realitySettings": {
                "show": False,
                "dest": c["reality_dest"],
                "xver": 0,
                "serverNames": [c["sni"]],
                "privateKey": c["reality_private"],
                "shortIds": [short_id],
            },
        },
        "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"], "routeOnly": True},
    }


def tls_inbound(c: dict, item: dict, devices: list[dict]) -> dict:
    from manager import store

    kind = store.protocol(item)
    protocol = store.wire_protocol(kind)
    field = "password" if protocol == "trojan" else "id"
    users = [{field: device["credential"], "email": device["id"]} for device in devices]
    settings = {"clients": users}
    if protocol == "vless":
        settings["decryption"] = "none"
    stream = {
        "network": "tcp",
        "security": "tls",
        "tlsSettings": {"minVersion": "1.2", "certificates": [{
            "certificateFile": c["node_tls_cert"], "keyFile": c["node_tls_key"],
        }]},
    }
    if kind in store.WS_PROTOCOLS:
        stream["network"] = "ws"
        stream["wsSettings"] = {"path": item["path"]}
    elif kind == "vless-xhttp":
        stream["network"] = "xhttp"
        stream["tlsSettings"]["alpn"] = ["h2"]
        stream["xhttpSettings"] = {"path": item["path"], "mode": "stream-up"}
    return {"tag": "managed-" + item["id"], "listen": "0.0.0.0", "port": item["port"],
            "protocol": protocol, "settings": settings, "streamSettings": stream}


def shadowsocks_config(c: dict) -> dict:
    config = {
        "server": "0.0.0.0",
        "server_port": c["ss_port"],
        "password": c["ss_password"],
        "method": c["ss_method"],
        "mode": "tcp_and_udp",
        "timeout": 300,
        "fast_open": True,
    }
    if bind := c.get("egress_ipv4"):
        config["outbound_bind_addr"] = bind
    return config


def hysteria_config(c: dict, *, data: Path | None = None, port: int | None = None, auth: dict | None = None) -> str:
    certs = (DATA if data is None else data) / "certs"
    # JSON is also YAML, so the same renderer can emit a single password or
    # a map of independent managed accounts without extra dependencies.
    config = {
        "listen": f":{c['hy2_port'] if port is None else port}",
        "tls": {"cert": str(certs / "hy2.crt"), "key": str(certs / "hy2.key")},
        "auth": auth if auth is not None else {"type": "password", "password": c["hy2_password"]},
        "obfs": {"type": "salamander", "salamander": {"password": c["hy2_obfs_password"]}},
        "acl": {"rules": [{
            "outbound": "reject", "match": " || ".join(f'cidr("{net}")' for net in LOCAL_NETWORKS),
        }]},
        "quic": {"initStreamReceiveWindow": 8388608, "maxStreamReceiveWindow": 8388608,
                 "initConnReceiveWindow": 20971520, "maxConnReceiveWindow": 20971520},
    }
    if bind := c.get("egress_ipv4"):
        config["outbounds"] = [{"name": "bound-v4", "type": "direct", "direct": {"mode": "4", "bindIPv4": bind}}]
        config["acl"]["rules"].append({"outbound": "reject", "match": 'cidr("::/0")'})
    # Hysteria serves its own 404 unless the operator has chosen an upstream.
    if c["masquerade_url"]:
        config["masquerade"] = {"type": "proxy", "proxy": {"url": c["masquerade_url"], "rewriteHost": True, "insecure": False}}
    return json.dumps(config, indent=2, ensure_ascii=False) + "\n"


def management_enabled(c: dict) -> bool:
    return c["panel_access"] != "legacy"


def _panel_routes(c: dict, hash_value: str, https: bool) -> str:
    security_headers = """            header {
                X-Content-Type-Options "nosniff"
                X-Frame-Options "DENY"
                Referrer-Policy "no-referrer"
                Permissions-Policy "geolocation=(), microphone=(), camera=()"
                Cache-Control "no-store"
"""
    if not management_enabled(c):
        security_headers += "                Content-Security-Policy \"default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'\"\n"
    if https:
        security_headers += '                Strict-Transport-Security "max-age=31536000"\n'
    security_headers += "                -Server\n            }\n"
    address_guard = ""
    hosts = c.get("panel_allow", [])
    if hosts:
        address_guard = f"        @untrusted not remote_ip 127.0.0.1 ::1 {' '.join(hosts)}\n        respond @untrusted 404\n"
    if management_enabled(c):
        handlers = f"""        handle {{
{security_headers}            reverse_proxy unix/{MANAGER_SOCKET} {{
                header_up -Authorization
                header_up X-Edge-HTTPS {1 if https else 0}
                header_up X-Edge-Client {{http.request.remote.host}}
            }}
        }}
"""
    else:
        handlers = _subscription_routes() + f"""        handle {{
            basic_auth {{
                "{c['panel_user']}" {hash_value}
            }}
{security_headers}            root * "{DATA / 'panel'}"
            file_server {{
                hide .*
            }}
        }}
"""
    return f"""    route {{
        @localHealth {{
            path /healthz
            remote_ip 127.0.0.1 ::1
        }}
        respond @localHealth "ok" 200
        respond /healthz 404
{address_guard}{handlers}    }}
"""


def _subscription_routes() -> str:
    # Only subscription files can be served by this unauthenticated handler.
    # The random token is the bearer credential; the management root is never
    # used here. Keep only the extensions actually produced by render_panel.
    return rf"""        @subscription path_regexp subscription ^/sub/[0-9a-fA-F]{{16,64}}(\.qx\.txt|\.txt|\.yaml)$
        handle @subscription {{
            uri strip_prefix /sub
            root * "{DATA / 'panel' / 'sub'}"
            header {{
                X-Content-Type-Options "nosniff"
                Cache-Control "no-store"
                Referrer-Policy "no-referrer"
                -Server
            }}
            file_server
        }}
"""


def _acme_tls(c: dict) -> str:
    # An explicit issuer needs its own CA/account options; do not rely on
    # global defaults being inherited by Caddy's explicit tls block.
    options = ""
    if c["acme_email"]:
        options += f'            email "{c["acme_email"]}"\n'
    if c["acme_ca"]:
        options += f'            dir "{c["acme_ca"]}"\n'
    return f"""    tls {{
        issuer acme {{
            disable_tlsalpn_challenge
{options}        }}
    }}
"""


def caddy_config(c: dict, password_hash: str) -> str:
    # Request paths can contain subscription credentials. Do not enable
    # per-site access logs; strip URI and headers from any server error logs.
    lines = [
        "{",
        "    admin off",
        "    persist_config off",
        f'    storage file_system "{DATA / "caddy" / "storage"}"',
        "    servers {",
        "        protocols h1 h2",
        "    }",
        "    log {",
        "        level INFO",
        "        format filter {",
        "            wrap json",
        "            fields {",
        "                request>uri delete",
        "                request>headers delete",
        "            }",
        "        }",
        "    }",
    ]
    legacy = c["panel_access"] == "legacy"
    if c["acme_enabled"]:
        lines.append(f"    http_port {c['caddy_http_port']}")
        if not legacy or c["nginx_forward"]:
            lines.append("    auto_https disable_redirects")
    else:
        lines.append("    auto_https off")
    lines.append("}")

    scheme = c["panel_scheme"]
    https = scheme == "https"

    def panel_site(host_part: str, tls_line: str) -> list[str]:
        block = ["", f"{scheme}://{host_part}:{c['panel_port']} {{"]
        if c["panel_access"] == "private":
            block.append("    bind 127.0.0.1")
        if tls_line:
            block.append(tls_line)
        block.append("    encode zstd gzip")
        block.append(_panel_routes(c, password_hash, https).rstrip())
        block.append("}")
        return block

    if https and c["domain"]:
        if c["panel_access"] == "public":
            # The domain site gets the real ACME certificate; the catch-all
            # keeps the self-signed node certificate so the console stays
            # reachable via the IP while issuance is pending.
            lines.extend(panel_site(c["domain"], _acme_tls(c).rstrip()))
            lines.extend(panel_site("", f'tls "{c["node_tls_cert"]}" "{c["node_tls_key"]}"'))
        else:
            lines.extend(panel_site(c["domain"], _acme_tls(c).rstrip()))
    elif https:
        lines.extend(panel_site("", f'tls "{c["node_tls_cert"]}" "{c["node_tls_key"]}"'))
    else:
        lines.extend(panel_site("", ""))

    if c["subscription_port"]:
        lines.extend(("", f"https://{c['domain']}:{c['subscription_port']} {{"))
        lines.append(_acme_tls(c).rstrip())
        lines.append("    route {")
        lines.append(_subscription_routes().rstrip())
        lines.extend(("        respond 404", "    }", "}"))

    if c["acme_enabled"] and (c["nginx_forward"] or not legacy):
        lines.extend(("", f"http://{c['domain']}:{c['caddy_http_port']} {{"))
        if c["nginx_forward"]:
            lines.append("    bind 127.0.0.1")
        if https and management_enabled(c) and c["panel_port"] == 443 and c["caddy_http_port"] == 80 and not c["nginx_forward"]:
            # HTTP-01 is handled by Caddy itself. For all other paths, only
            # redirect to the configured HTTPS host; never serve logins on port 80.
            lines.extend(("    route {",))
            if hosts := c.get("panel_allow"):
                lines.append(f"        @untrusted not remote_ip 127.0.0.1 ::1 {' '.join(hosts)}")
                lines.append("        respond @untrusted 404")
            lines.extend((f"        redir https://{c['domain']}{{uri}} 308", "    }", "}"))
        else:
            lines.extend(("    respond 404", "}"))
    return "\n".join(lines) + "\n"


def validate_configs(c: dict) -> None:
    if env_bool("EDGE_SKIP_VALIDATE", False):
        return
    if "vless" in c["protocols"]:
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


def node_name(c: dict, protocol: str) -> str:
    return f"{c['node_prefix']}-{NODE_META[protocol][0]}"


def node_uri(c: dict, protocol: str) -> str:
    host = url_host(c["node_host"])
    name = quote(node_name(c, protocol), safe="")
    if protocol == "vless":
        params = urlencode({
            "encryption": "none", "security": "reality", "sni": c["sni"],
            "fp": "chrome", "pbk": c["reality_public"], "sid": c["short_id"],
            "type": "tcp", "flow": "xtls-rprx-vision",
        })
        return f"vless://{c['uuid']}@{host}:{c['vless_port']}?{params}#{name}"
    if protocol == "ss2022":
        user = base64.urlsafe_b64encode(f"{c['ss_method']}:{c['ss_password']}".encode()).decode().rstrip("=")
        return f"ss://{user}@{host}:{c['ss_port']}#{name}"
    params = urlencode({
        "sni": c["hy2_sni"], "insecure": "1", "obfs": "salamander",
        "obfs-password": c["hy2_obfs_password"],
    })
    return f"hysteria2://{quote(c['hy2_password'], safe='')}@{host}:{c['hy2_port']}?{params}#{name}"


def protocols_for(c: dict) -> list[str]:
    # edge rebuild also accepts pre-2.0 runtime files.
    return [name for name in c.get("protocols", PROTOCOL_SERVICES) if name in PROTOCOL_SERVICES]


def node_uris(c: dict) -> tuple[str, ...]:
    return tuple(node_uri(c, protocol) for protocol in protocols_for(c))


def clash_yaml(c: dict) -> str:
    protocols = protocols_for(c)
    if not protocols:
        return "proxies: []\n"
    # JSON is valid YAML and avoids implicitly typed keys/values. Keep the
    # legacy full-profile format; a node-only provider is a separate export.
    def q(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    blocks = []
    for protocol in protocols:
        name = q(node_name(c, protocol))
        if protocol == "vless":
            blocks.append(f"""  - name: {name}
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
      support-x25519mlkem768: true
""")
        elif protocol == "ss2022":
            blocks.append(f"""  - name: {name}
    type: ss
    server: {q(c['node_host'])}
    port: {c['ss_port']}
    cipher: {q(c['ss_method'])}
    password: {q(c['ss_password'])}
    udp: true
""")
        else:
            blocks.append(f"""  - name: {name}
    type: hysteria2
    server: {q(c['node_host'])}
    port: {c['hy2_port']}
    password: {q(c['hy2_password'])}
    sni: {q(c['hy2_sni'])}
    skip-cert-verify: true
    obfs: salamander
    obfs-password: {q(c['hy2_obfs_password'])}
""")
    group = "".join(f"      - {q(node_name(c, protocol))}\n"
                    for protocol in ("hysteria2", "vless", "ss2022") if protocol in protocols)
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
{''.join(blocks)}proxy-groups:
  - name: PROXY
    type: select
    proxies:
{group}      - DIRECT
rules:
  - GEOIP,LAN,DIRECT
  - MATCH,PROXY
"""


def qx_lines(c: dict) -> str:
    lines = ["; Quantumult X native server_local lines",
             "; Paste supported lines into the [server_local] section."]
    host = c["node_host"]
    for protocol in protocols_for(c):
        name = node_name(c, protocol)
        if protocol == "vless":
            lines.append(f"vless={host}:{c['vless_port']}, method=none, password={c['uuid']}, obfs=over-tls, obfs-host={c['sni']}, reality-base64-pubkey={c['reality_public']}, reality-hex-shortid={c['short_id']}, vless-flow=xtls-rprx-vision, udp-relay=true, fast-open=false, tag={name}")
        elif protocol == "ss2022":
            lines.append(f"shadowsocks={host}:{c['ss_port']}, method={c['ss_method']}, password={c['ss_password']}, udp-relay=true, tag={name}")
        else:
            lines.append(f"hysteria2={host}:{c['hy2_port']}, password={c['hy2_password']}, salamander-password={c['hy2_obfs_password']}, tls-host={c['hy2_sni']}, tls-verification=false, udp-relay=true, tag={name}")
    return "\n".join(lines) + "\n"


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

    protocols = protocols_for(c)
    uris = {protocol: node_uri(c, protocol) for protocol in protocols}
    sub_plain = "\n".join(uris.values()) + "\n"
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
    for protocol, (_, stem) in NODE_META.items():
        if protocol in uris:
            atomic_write(links_dir / f"{stem}.txt", uris[protocol] + "\n", 0o600)
        else:
            (links_dir / f"{stem}.txt").unlink(missing_ok=True)
            for directory in (qr_dir, qr_link_dir):
                (directory / f"{stem}.png").unlink(missing_ok=True)
    atomic_write(links_dir / "all.txt", sub_plain, 0o600)
    atomic_write(links_dir / "clash.yaml", clash_yaml(c), 0o600)
    atomic_write(links_dir / "qx.txt", qx_lines(c), 0o600)

    qr_items = [(f"{NODE_META[protocol][1]}.png", uri) for protocol, uri in uris.items()]
    remote_sub = c.get("public_subscription", True)
    if remote_sub:
        qr_items.append(("sub.png", c["sub_url"]))
    else:
        for directory in (qr_dir, qr_link_dir):
            (directory / "sub.png").unlink(missing_ok=True)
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

    endpoint_host = url_host(c["node_host"])
    details = {
        "vless": ("VLESS", "TCP · REALITY", [("SNI", c["sni"]), ("流控", "XTLS Vision")]),
        "ss2022": ("SS2022", "TCP + UDP · AEAD", [("加密", c["ss_method"])]),
        "hysteria2": ("HYSTERIA2", "UDP · QUIC", [("证书", "自签 · 未验证")]),
    }
    cards = "".join(
        card(stem, node_name(c, protocol), f"{endpoint_host}:{c[stem + '_port']}",
             *details[protocol], uri, f"{stem}.png")
        for protocol, uri in uris.items()
        for _, stem in (NODE_META[protocol],)
    )

    template = TEMPLATE.read_text(encoding="utf-8")
    security_note = (
        "面板只在本机监听，通过 SSH 隧道访问。" if c.get("panel_access") == "private"
        else "面板对外监听。建议限制来源 IP 或改用私有面板。"
    ) + "导出的文件、链接和二维码包含节点凭据，请勿公开。"
    if remote_sub:
        sub_share = (
            '<div class="url-row">'
            f'<code>{html.escape(c["sub_url"])}</code>'
            f'<button class="copy" data-copy="{html.escape(c["sub_url"], quote=True)}">复制订阅</button>'
            '</div>'
        )
        sub_qr = '<div class="qr-box"><img src="qr/sub.png" alt="订阅二维码"><span>扫码订阅</span></div>'
    else:
        sub_share = '<p>未开启公开订阅，可下载配置文件或直接扫下方节点的二维码。</p>'
        sub_qr = ""
    sub_paths = (c["sub_url"], c["clash_url"], c["qx_url"]) if remote_sub else (
        f"/sub/{token}.txt", f"/sub/{token}.yaml", f"/sub/{token}.qx.txt"
    )
    page = (
        template.replace("{{BRAND}}", html.escape(c["brand"]))
        .replace("{{BRAND_SHORT}}", html.escape(c["brand_short"]))
        .replace("{{LOCATION}}", html.escape(c["location"]))
        .replace("{{PROTOCOLS}}", str(len(protocols)))
        .replace("{{IP}}", html.escape(c["public_host"]))
        .replace("{{ACTIVE_PROTOCOLS}}", html.escape(" · ".join(NODE_META[p][0] for p in protocols)))
        .replace("{{MANAGE_LINK}}", '<a class="btn" href="{{CONSOLE_PATH}}">打开管理后台</a>'
                 if management_enabled(c) else "")
        .replace("{{SUB_SHARE}}", sub_share)
        .replace("{{SUB_QR}}", sub_qr)
        .replace("{{SUB_URL}}", html.escape(sub_paths[0], quote=True))
        .replace("{{CLASH_URL}}", html.escape(sub_paths[1], quote=True))
        .replace("{{QX_URL}}", html.escape(sub_paths[2], quote=True))
        .replace("{{GENERATED}}", html.escape(c["generated_at"]))
        .replace("{{SECURITY_NOTE}}", html.escape(security_note))
        .replace("{{NODE_CARDS}}", cards)
    )
    atomic_write(panel / "index.html", page)


def runtime_env(c: dict) -> str:
    values = {
        "EDGE_MODE": c["mode"],
        "EDGE_ACTIVE_PROTOCOLS": ",".join(c["protocols"]),
        "EDGE_DOMAIN": c["domain"],
        "EDGE_PUBLIC_IP": c["public_ip"],
        "EDGE_PUBLIC_HOST": c["public_host"],
        "EDGE_PANEL_ACCESS": c["panel_access"],
        "EDGE_PANEL_SCHEME": c["panel_scheme"],
        "EDGE_PANEL_PORT": str(c["panel_port"]),
        "EDGE_SUBSCRIPTION_PORT": str(c["subscription_port"]),
        "EDGE_PANEL_USER": c["panel_user"],
        "EDGE_PANEL_URL": c["panel_url"],
        "EDGE_VLESS_PORT": str(c["vless_port"]),
        "EDGE_SS_PORT": str(c["ss_port"]),
        "EDGE_HY2_PORT": str(c["hy2_port"]),
        "EDGE_CADDY_HTTP_PORT": str(c["caddy_http_port"]),
    }
    return "".join(f"{key}={shlex.quote(value)}\n" for key, value in values.items())


def write_supervisor_config(protocols: list[str], manage: bool = False) -> None:
    template = Path(env("EDGE_SUPERVISOR_TEMPLATE", "/etc/supervisord.conf")).read_text(encoding="utf-8")
    daemons = ["caddy", *(PROTOCOL_SERVICES[name] for name in protocols)]
    if manage:
        daemons.append("manager")
    enabled = {f"[program:{service}]" for service in daemons}
    if env_bool("EDGE_LOGPIPE", True):
        enabled.add("[program:logpipe]")
    lines = []
    include = True
    for line in template.splitlines():
        if line.startswith("["):
            include = not line.startswith("[program:") or line in enabled
        if include:
            lines.append(line)
    # Follow only enabled daemon logs. Otherwise tail would wait for inactive
    # log files and replay stale data from a previously enabled protocol.
    runtime = "\n".join(lines) + "\n"
    runtime = runtime.replace("@ACTIVE_LOGS@", " ".join(f"@DATA@/logs/{name}.log" for name in daemons))
    for marker, path in (("@DATA@", DATA), ("@RUN@", RUN_DIR), ("@BIN@", BIN_DIR), ("@LIB@", LIB_DIR)):
        runtime = runtime.replace(marker, str(path))
    atomic_write(RUN_DIR / "edge-supervisord.conf", runtime, 0o600)


def bootstrap() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA, 0o700)
    for sub in (
        "xray",
        "shadowsocks",
        "hysteria",
        "sing-box",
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

    protocols = enabled_protocols()
    access = panel_access()
    if access == "legacy" and not (DATA / "runtime.json").exists():
        raise ConfigError("legacy is available only to preserve a previous deployment")
    secrets_value = ensure_secrets(protocols, legacy=access == "legacy")
    c = build_config(secrets_value, protocols)
    password_hash = caddy_hash(c["panel_password"]) if access == "legacy" else ""
    if access != "legacy":
        from manager.auth import Auth

        old_path = DATA / "runtime.json"
        old = read_json(old_path) if old_path.exists() else {}
        # Preserve earlier operators; never reopen setup when an account exists.
        Auth(DATA).initialize(old.get("panel_user", ""), old.get("panel_password", ""))

    from manager import configs, egress, firewall, store

    state, revoked = store.existing_state(DATA / store.FILENAME)
    store.validate_ports(c, state)
    # A public panel serves HTTPS for any SNI, so it always needs the
    # self-signed node certificate even without VLESS listeners.
    if c["panel_access"] == "public" or "singbox" in protocols or (
        "vless" in protocols and (management_enabled(c) or any(
            store.protocol(item) in store.TLS_PROTOCOLS for item in state["inbounds"]
        ))
    ):
        configure_node_tls(c, DATA)
    if "hysteria2" in protocols:
        cert, key = ensure_cert(c["domain"], c["public_ip"], c["hy2_sni"], DATA)
        c["cert_path"] = str(cert)
        c["key_path"] = str(key)
        c["hy2_cert_pin"] = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()
    if "ss2022" in protocols:
        blocked = (*LOCAL_NETWORKS, *egress.ss_native_ipv6_networks()) if c["egress_ipv4"] else LOCAL_NETWORKS
        atomic_write(DATA / SS_EGRESS_ACL, "[outbound_block_list]\n" + "\n".join(blocked) + "\n", 0o600)
    files = configs.render(c, state, revoked, DATA)
    for path, content in files.values():
        atomic_write(path, content, 0o600)
    atomic_write(DATA / "caddy" / "Caddyfile", caddy_config(c, password_hash), 0o600)
    run(["caddy", "fmt", "--overwrite", str(DATA / "caddy" / "Caddyfile")])
    atomic_write(DATA / "runtime.env", runtime_env(c), 0o600)

    validate_configs(c)
    if "sing-box" in files:
        run(["sing-box", "check", "-c", str(files["sing-box"][0])])
    render_panel(c)
    firewall.publish(DATA, c, state, revoked)

    # runtime.json is root-only and contains the generated credentials.  It is
    # used by `edge rebuild` and by the operator CLI; it is never served.
    runtime = dict(c)
    if password_hash:
        runtime["panel_password_hash"] = password_hash
    write_json(DATA / "runtime.json", runtime, 0o600)

    log(f"ready: mode={c['mode']} panel={console_url(c)}")
    log(f"enabled protocols: {', '.join(protocols)}")
    if c["acme_enabled"]:
        log(f"ACME HTTP port: {c['caddy_http_port']} (Nginx forwarding: {c['nginx_forward']})")
    log(f"credentials are stored in {DATA / 'secrets.json'} (mode 0600)")


def rebuild_panel() -> None:
    runtime_file = DATA / "runtime.json"
    if not runtime_file.exists():
        bootstrap()
        return
    c = read_json(runtime_file)
    render_panel(c)
    log(f"panel rebuilt: {console_url(c)}")


def print_credentials() -> None:
    runtime = read_json(DATA / "runtime.json")
    print(f"panel: {console_url(runtime)}")
    if runtime["panel_access"] == "legacy":
        print(f"user:  {runtime['panel_user']}")
        print(f"pass:  {runtime['panel_password']}")
    else:
        from manager.auth import Auth

        username, claim = Auth(DATA).identity()
        if claim:
            print(f"setup: {claim}  (one-time code; open the panel URL above)")
        else:
            print(f"user:  {username}  (password is not stored in plaintext)")
    if runtime.get("public_subscription", True):
        print(f"sub:   {runtime['sub_url']}")


def reset_login() -> None:
    from manager.auth import Auth

    if not management_enabled(read_json(DATA / "runtime.json")):
        raise ConfigError("migrate from legacy mode before resetting web login")
    Auth(DATA).reset()
    print_credentials()


def print_info() -> None:
    runtime = read_json(DATA / "runtime.json")
    print(f"EdgeStack {runtime.get('version', VERSION)}")
    print(f"mode:     {runtime['mode']}")
    print(f"panel:    {console_url(runtime)}")
    if runtime.get("panel_access") == "private":
        port = runtime["panel_port"]
        print(f"tunnel:   ssh -N -L 127.0.0.1:{port}:127.0.0.1:{port} USER@{runtime['public_ip']}")
    print("account:  run edge credentials for the setup code or existing username")
    if "singbox" in runtime.get("protocols", []):
        print("sing-box: AnyTLS and TUIC listeners start only when a managed device is added")
    print("sub:      " + ("public (see edge credentials)" if runtime.get("public_subscription", True)
                            else "private downloads only"))
    for protocol in protocols_for(runtime):
        label, stem = NODE_META[protocol]
        print(f"{label + ':':9} {url_host(runtime['node_host'])}:{runtime[stem + '_port']}")


def main(argv: list[str]) -> int:
    sys.dont_write_bytecode = True
    command = argv[1] if len(argv) > 1 else "bootstrap"
    try:
        if command == "bootstrap":
            bootstrap()
        elif command == "install-preflight":
            install_preflight()
        elif command == "egress-preflight":
            from manager import egress

            egress.settings()
        elif command == "detect-ip":
            print(detect_public_ip(""))
        elif command == "bind-domain":
            bind_domain(argv[2] if len(argv) > 2 else "")
        elif command == "panel":
            rebuild_panel()
        elif command == "panel-access":
            print(panel_access())
        elif command == "panel-path":
            print(panel_prefix())
        elif command == "protocols":
            print(",".join(enabled_protocols()))
        elif command == "upgrade-settings":
            panel_port = argv[3] if len(argv) > 3 else ""
            c = upgrade_settings(argv[2] if len(argv) > 2 else "", panel_port)
            print("EDGE_PROTOCOLS=" + ",".join(c["protocols"]))
            for key in ("vless_port", "ss_port", "hy2_port"):
                print(f"EDGE_{key.upper()}={c[key]}")
            if panel_port:
                print(f"EDGE_PANEL_PORT={c['panel_port']}")
        elif command == "managed-ports":
            from manager import store

            state, _ = store.existing_state(DATA / store.FILENAME)
            protocols = enabled_protocols()
            templates = store.available_protocols({"protocols": protocols})
            pairs = {address for item in state["inbounds"] if store.protocol(item) in templates
                     for address in store.sockets(store.protocol(item), item["port"])}
            print("\n".join(f"{transport}:{port}" for transport, port in sorted(pairs)))
        elif command in ("supervisor-config", "prepare"):
            if command == "prepare":
                bootstrap()
            from manager import configs, store

            c = read_json(DATA / "runtime.json")
            state, revoked = store.existing_state(DATA / store.FILENAME)
            files = configs.render(c, state, revoked, DATA)
            atomic_write(Path(configs.MANAGED_SUPERVISOR), configs.supervisor_programs(files), 0o600)
            write_supervisor_config(protocols_for(c), management_enabled(c))
        elif command == "doctor":
            from manager import doctor

            return doctor.main(argv[2:], DATA)
        elif command == "credentials":
            print_credentials()
        elif command == "reset-login":
            reset_login()
        elif command == "info":
            print_info()
        elif command in {"links", "sub"}:
            print((DATA / "links" / ("all.txt" if command == "links" else "sub.txt")).read_text(), end="")
        else:
            print("usage: edge.py {bootstrap|prepare|install-preflight|egress-preflight|detect-ip|bind-domain|panel|panel-access|panel-path|protocols|upgrade-settings|managed-ports|supervisor-config|doctor|credentials|reset-login|info|links|sub}", file=sys.stderr)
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
