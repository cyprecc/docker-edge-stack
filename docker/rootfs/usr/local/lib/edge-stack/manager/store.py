"""Versioned state for inbounds, devices and revoked credentials."""
from __future__ import annotations

import base64
import hmac
import json
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

FILENAME = "management.sqlite3"
DEFAULT_INBOUND = "default"  # The original, deployment-managed VLESS port.
PROTOCOLS = {
    "vless": ("VLESS REALITY", ("tcp",)),
    "ss2022": ("Shadowsocks 2022", ("tcp", "udp")),
    "hysteria2": ("Hysteria2", ("udp",)),
    "trojan": ("Trojan TLS", ("tcp",)),
    "vless-ws": ("VLESS TLS / WebSocket", ("tcp",)),
    "vless-xhttp": ("VLESS TLS / XHTTP", ("tcp",)),
    "vmess-ws": ("VMess TLS / WebSocket", ("tcp",)),
    "ss-aead": ("Shadowsocks AEAD", ("tcp", "udp")),
    "anytls": ("AnyTLS", ("tcp",)),
    "tuic": ("TUIC v5", ("udp",)),
}
TLS_PROTOCOLS = ("trojan", "vless-ws", "vmess-ws", "vless-xhttp")
WS_PROTOCOLS = ("vless-ws", "vmess-ws")
PATH_PROTOCOLS = (*WS_PROTOCOLS, "vless-xhttp")
SING_PROTOCOLS = ("anytls", "tuic")
DEPLOYMENT_PORTS = {"vless": "vless_port", "ss2022": "ss_port", "hysteria2": "hy2_port"}
AEAD_METHOD = "chacha20-ietf-poly1305"
MAX_INBOUNDS = 16
MAX_DEVICES = 256
MAX_REVISIONS = 50


class Error(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def empty() -> dict:
    return {"inbounds": [], "devices": []}


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self, *, readonly: bool = False):
        if readonly:
            db = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
        else:
            db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def initialize(self) -> None:
        with self.connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 1:
                return
            if version != 0:
                raise Error("管理数据库版本不受支持。", 503)
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS revisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS active (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    revision INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS revoked (credential TEXT PRIMARY KEY);
                INSERT OR IGNORE INTO active VALUES (1, 0);
                PRAGMA user_version = 1;
                COMMIT;
            """)
        self.path.chmod(0o600)

    @staticmethod
    def active(db) -> tuple[int, dict]:
        row = db.execute("SELECT revision FROM active WHERE id = 1").fetchone()
        return row["revision"], Store.revision(db, row["revision"])

    @staticmethod
    def revision(db, number: int) -> dict:
        if number == 0:
            return empty()
        row = db.execute("SELECT state FROM revisions WHERE id = ?", (number,)).fetchone()
        if not row:
            raise Error("这个配置版本不存在或已清理。", 404)
        return json.loads(row["state"])

    @staticmethod
    def revoked(db) -> set[str]:
        return {row[0] for row in db.execute("SELECT credential FROM revoked")}

    @staticmethod
    def history(db) -> list[dict]:
        return [dict(row) for row in db.execute(
            "SELECT id, created, action FROM revisions ORDER BY id DESC LIMIT 15"
        )]

    @staticmethod
    def commit(db, action: str, state: dict, revoked: set[str]) -> int:
        row = db.execute("INSERT INTO revisions (created, action, state) VALUES (?, ?, ?)",
                         (int(time.time()), action, json.dumps(state, ensure_ascii=False)))
        number = row.lastrowid
        db.execute("UPDATE active SET revision = ? WHERE id = 1", (number,))
        db.executemany("INSERT OR IGNORE INTO revoked (credential) VALUES (?)", ((key,) for key in revoked))
        db.execute("DELETE FROM revisions WHERE id NOT IN (SELECT id FROM revisions ORDER BY id DESC LIMIT ?)",
                   (MAX_REVISIONS,))
        return number


def existing_state(path: Path) -> tuple[dict, set[str]]:
    if not path.exists():
        return empty(), set()
    with Store(path).connect(readonly=True) as db:
        db.execute("BEGIN")
        return Store.active(db)[1], Store.revoked(db)


def protocol(item: dict) -> str:
    # All inbounds persisted by the first manager were VLESS.
    return item.get("protocol", "vless")


def inbounds_for(runtime: dict, state: dict) -> list[dict]:
    return [{"id": DEFAULT_INBOUND, "name": "默认 VLESS", "protocol": "vless",
             "port": runtime["vless_port"], "short_id": runtime.get("short_id"), "enabled": True}, *state["inbounds"]]


def sockets(kind: str, port: int) -> set[tuple[str, int]]:
    return {(transport, port) for transport in PROTOCOLS[kind][1]}


def socket_label(kind: str) -> str:
    return "+".join(PROTOCOLS[kind][1]).upper()


def available_protocols(runtime: dict) -> tuple[str, ...]:
    enabled = tuple(runtime["protocols"])
    if "vless" in enabled:
        enabled += TLS_PROTOCOLS
    if "ss2022" in enabled:
        enabled += ("ss-aead",)
    if "singbox" in enabled:
        enabled += SING_PROTOCOLS
    return tuple(kind for kind in PROTOCOLS if kind in enabled)


def requires(kind: str) -> str:
    if kind in TLS_PROTOCOLS:
        return "vless"
    if kind in SING_PROTOCOLS:
        return "singbox"
    return "ss2022" if kind == "ss-aead" else kind


def wire_protocol(kind: str) -> str:
    return kind.removesuffix("-ws").removesuffix("-xhttp")


def inbound_active(runtime: dict, item: dict) -> bool:
    return item["enabled"] and protocol(item) in available_protocols(runtime)


def label(value: str) -> str:
    value = value.strip()
    if not value or len(value) > 48 or not value.isprintable():
        raise Error("名称须为 1–48 个可显示字符。")
    return value


def key2022() -> str:
    return base64.b64encode(secrets.token_bytes(16)).decode()


def add_inbound(state: dict, fields: dict, runtime: dict) -> dict:
    if len(state["inbounds"]) >= MAX_INBOUNDS:
        raise Error("已达到托管入站数量上限。")
    kind = fields["protocol"]
    if kind not in available_protocols(runtime):
        raise Error("请先在部署中启用该协议。")
    name = label(fields["name"])
    raw = fields["port"]
    if not re.fullmatch(r"[0-9]{1,5}", raw) or not 1 <= int(raw) <= 65535:
        raise Error("请填写 1–65535 内的端口。")
    item = {"id": uuid.uuid4().hex, "name": name, "protocol": kind, "port": int(raw), "enabled": True}
    if kind == "vless":
        item["short_id"] = secrets.token_hex(8)
    elif kind == "ss2022":
        item["server_key"] = key2022()
    elif kind in PATH_PROTOCOLS:
        path = fields.get("path", "").strip()
        if path and not re.fullmatch(r"/[A-Za-z0-9_/-]{1,95}", path):
            raise Error("传输路径须以 / 开头，只含字母、数字、下划线、连字符和斜线。")
        item["path"] = path or ("/http/" if kind == "vless-xhttp" else "/ws/") + item["id"]
    state["inbounds"].append(item)
    return item


def add_device(state: dict, fields: dict, runtime: dict, revoked: set[str]) -> dict:
    if len(state["devices"]) >= MAX_DEVICES:
        raise Error("已达到设备数量上限。")
    name = label(fields["name"])
    parent = fields["inbound"]
    inbound = find(inbounds_for(runtime, state), parent, "入站")
    if not inbound_active(runtime, inbound):
        raise Error("请先启用这条入站。", 409)
    kind = protocol(inbound)
    if kind == "ss-aead" and permitted_devices(state, parent, revoked):
        raise Error("传统 Shadowsocks 每个端口只支持一个设备。请另建入站或选择 Shadowsocks 2022。", 409)
    if kind == "vless" or kind in PATH_PROTOCOLS:
        credential = str(uuid.uuid4())
    elif kind == "ss2022":
        credential = key2022()
    else:
        credential = secrets.token_hex(24)
    item = {"id": uuid.uuid4().hex, "inbound": parent, "name": name, "credential": credential,
            "protocol": kind}
    if kind == "tuic":
        item["uuid"] = str(uuid.uuid4())
    state["devices"].append(item)
    return item


def find(items: list[dict], ident: str, subject: str) -> dict:
    for item in items:
        if item["id"] == ident:
            return item
    raise Error(f"找不到这个{subject}。", 404)


def device_view(item: dict, revoked: set[str]) -> dict:
    return {key: item[key] for key in ("id", "inbound", "name")} | {
        "protocol": protocol(item), "active": item["credential"] not in revoked,
    }


def permitted_devices(state: dict, inbound: str, revoked: set[str]) -> list[dict]:
    return [item for item in state["devices"] if item["inbound"] == inbound and item["credential"] not in revoked]


def managed_inbounds(runtime: dict, state: dict, kind: str) -> list[dict]:
    return [item for item in state["inbounds"] if protocol(item) == kind and inbound_active(runtime, item)]


def deployment_sockets(runtime: dict, kind: str) -> set[tuple[str, int]]:
    field = DEPLOYMENT_PORTS.get(kind)
    return sockets(kind, runtime[field]) if field else set()


def reserved_sockets(runtime: dict) -> set[tuple[str, int]]:
    ports = {("tcp", runtime["panel_port"])}
    for name in ("subscription_port", "caddy_http_port"):
        if runtime.get(name):
            ports.add(("tcp", runtime[name]))
    # Nginx accepts public HTTP-01 on 80 even when Caddy is on 8080.
    if runtime.get("acme_enabled"):
        ports.add(("tcp", 80))
    for kind in runtime["protocols"]:
        ports.update(deployment_sockets(runtime, kind))
    return ports


def validate_ports(runtime: dict, state: dict) -> None:
    occupied = reserved_sockets(runtime)
    available = available_protocols(runtime)
    for item in state["inbounds"]:
        kind = protocol(item)
        if kind not in available:
            continue
        listeners = sockets(kind, item["port"])
        if occupied & listeners:
            raise Error(f"{socket_label(kind)} {item['port']} 与另一条入站或部署端口冲突。", 409)
        occupied.update(listeners)


def preview_token(secret: bytes, operation: str, revision: int, fields: dict) -> str:
    payload = json.dumps([operation, revision, fields], sort_keys=True, ensure_ascii=False).encode()
    return hmac.digest(secret, payload, "sha256").hex()
