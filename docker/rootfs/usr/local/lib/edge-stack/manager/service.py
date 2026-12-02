"""Validate and activate changes without reloading unrelated listeners."""
from __future__ import annotations

import re
import sqlite3
import subprocess
from copy import deepcopy
from pathlib import Path

import edge
from manager import configs, firewall, store
from manager.store import Error

FIELDS = {
    "inbound": ("name", "protocol", "port", "path", "first_device"),
    "toggle": ("inbound",),
    "device": ("name", "inbound"),
    "revoke": ("device",),
    "rollback": ("target",),
}


def listeners() -> set[tuple[str, int]]:
    result = command(["ss", "-H", "-lntu"], "无法读取本机监听端口。", timeout=3)
    return {(parts[0], int(parts[4].rsplit(":", 1)[1])) for line in result.stdout.splitlines() if (parts := line.split())}


def supervisor(*args: str) -> None:
    command(["supervisorctl", "-c", configs.SUPERVISOR_CONFIG, *args],
            "代理服务无法应用配置。", timeout=22)


def check_available(before: dict, after: dict, extra: set[tuple[str, int]] | None = None) -> None:
    added = (set().union(*after.values()) | (extra or set())) - set().union(*before.values())
    if added and (busy := added & listeners()):
        transport, port = min(busy)
        raise Error(f"{transport.upper()} {port} 已被本机服务监听。", 409)


def command(args: list[str], message: str, *, timeout: int = 12) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Error(message, 503) from exc
    if result.returncode:
        raise Error(message, 503)
    return result


class Manager:
    def __init__(self, data: Path):
        self.data = data
        self.store = store.Store(data / store.FILENAME)
        self.store.initialize()

    @property
    def runtime(self) -> dict:
        # Re-read on every request so domain binds applied via `edge.py
        # bind-domain` are visible without restarting this process.
        return edge.read_json(self.data / "runtime.json")

    def snapshot(self) -> tuple[int, dict, set[str], list[dict]]:
        with self.store.connect(readonly=True) as db:
            db.execute("BEGIN")
            number, state = self.store.active(db)
            return number, state, self.store.revoked(db), self.store.history(db)

    def prepare(self, db, operation: str, fields: dict, current: dict, revoked: set[str]):
        state = deepcopy(current)
        newly_revoked = set()
        extra = set()
        created = None
        if operation == "inbound":
            item = store.add_inbound(state, fields, self.runtime)
            kind = store.protocol(item)
            extra = store.sockets(kind, item["port"])
            summary = f"新建 {item['name']} · {store.PROTOCOLS[kind][0]} · {store.socket_label(kind)} {item['port']}"
            if fields.get("first_device", "").strip():
                created = store.add_device(state, {"name": fields["first_device"], "inbound": item["id"]}, self.runtime, revoked)
                summary += f"，同时为 {created['name']} 创建可导入凭据。"
            else:
                summary += "。添加首台设备后才监听。"
        elif operation == "toggle":
            item = store.find(state["inbounds"], fields["inbound"], "入站")
            if store.protocol(item) not in store.available_protocols(self.runtime):
                raise Error("该协议未在部署中启用。", 409)
            item["enabled"] = not item["enabled"]
            verb = "启用" if item["enabled"] else "暂停"
            summary = f"{verb}入站：{item['name']}。此操作不轮换凭据。"
        elif operation == "device":
            created = store.add_device(state, fields, self.runtime, revoked)
            summary = f"添加设备：{created['name']}。为此设备生成独立凭据。"
        elif operation == "revoke":
            item = store.find(state["devices"], fields["device"], "设备")
            if item["credential"] in revoked:
                raise Error("此设备已撤销。", 409)
            newly_revoked.add(item["credential"])
            summary = f"撤销设备：{item['name']}。该设备的旧配置将失效，回滚也不会恢复其凭据。"
        elif operation == "rollback":
            raw = fields["target"]
            if not re.fullmatch(r"[0-9]{1,16}", raw):
                raise Error("配置版本无效。")
            target = int(raw)
            state = self.store.revision(db, target)
            summary = f"恢复托管配置版本 #{target}。只恢复入站和设备关系，不恢复已撤销的凭据。"
        else:
            raise Error("不支持此操作。")

        store.validate_ports(self.runtime, state)
        before_sockets = configs.program_sockets(self.runtime, current, revoked)
        after_sockets = configs.program_sockets(self.runtime, state, revoked | newly_revoked)
        check_available(before_sockets, after_sockets, extra)
        return state, newly_revoked, summary, created and created["id"]

    def firewall_status(self) -> str:
        return firewall.hint(self.data)

    def preview(self, number: int, operation: str, fields: dict) -> tuple[str, str]:
        with self.store.connect(readonly=True) as db:
            db.execute("BEGIN")
            current, before = self.store.active(db)
            self.require_revision(number, current)
            revoked = self.store.revoked(db)
            state, newly_revoked, summary, _ = self.prepare(db, operation, fields, before, revoked)
            previous = configs.render(self.runtime, before, revoked, self.data)
            candidate = configs.render(self.runtime, state, revoked | newly_revoked, self.data)
            return summary, impact(diff(previous, candidate))

    @staticmethod
    def require_revision(expected: int, current: int) -> None:
        if expected != current:
            raise Error("配置已被更新，请返回页面后重新预览。", 409)

    def apply(self, number: int, operation: str, fields: dict) -> str | None:
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current, before = self.store.active(db)
            self.require_revision(number, current)
            revoked = self.store.revoked(db)
            state, newly_revoked, summary, device = self.prepare(db, operation, fields, before, revoked)
            after = revoked | newly_revoked
            previous = configs.render(self.runtime, before, revoked, self.data)
            candidate = configs.render(self.runtime, state, after, self.data)
            changed = diff(previous, candidate)
            validate(candidate, changed)
            try:
                self.activate(previous, candidate, changed, configs.program_sockets(self.runtime, state, after))
                firewall.publish(self.data, self.runtime, state, after)
                self.store.commit(db, summary, state, newly_revoked)
                db.commit()
            except (Error, OSError, sqlite3.Error) as exc:
                try:
                    self.activate(candidate, previous, changed, configs.program_sockets(self.runtime, before, revoked))
                    firewall.publish(self.data, self.runtime, before, revoked)
                except (Error, OSError) as rollback_error:
                    raise Error("应用失败，未能恢复服务。请检查运行日志并重启容器。", 503) from rollback_error
                raise Error("应用失败，已恢复之前的代理配置。", 503) from exc
        return device

    def activate(self, previous: dict, candidate: dict, changed: list[str], expected: dict) -> None:
        for name in changed:
            if name in candidate:
                path, content = candidate[name]
                edge.atomic_write(path, content, 0o600)

        # Update the include only when a managed daemon is added or removed.
        before_programs = configs.supervisor_programs(previous)
        after_programs = configs.supervisor_programs(candidate)
        if before_programs != after_programs:
            edge.atomic_write(Path(configs.MANAGED_SUPERVISOR), after_programs, 0o600)
            supervisor("reread")
            groups = sorted(name for name in changed if (name in previous) != (name in candidate))
            supervisor("update", *groups)
        for name in changed:
            if name in previous and name in candidate:
                supervisor("restart", name)
            elif name not in candidate:
                previous[name][0].unlink(missing_ok=True)
        active = [name for name in changed if name in candidate]
        if active:
            supervisor("status", *active)
            if not set().union(*(expected[name] for name in active)) <= listeners():
                raise Error("代理未监听预期端口。", 503)

    def export(self, ident: str) -> tuple[dict, dict]:
        _, state, revoked, _ = self.snapshot()
        device = store.find(state["devices"], ident, "设备")
        inbound = store.find(store.inbounds_for(self.runtime, state), device["inbound"], "入站")
        if device["credential"] in revoked or not store.inbound_active(self.runtime, inbound):
            raise Error("此设备的凭据已撤销，或其入站已暂停。", 409)
        return inbound, device

    def bind_domain(self, domain: str) -> list[str]:
        try:
            result = subprocess.run(
                ["python3", str(edge.LIB_DIR / "edge.py"), "bind-domain", domain],
                capture_output=True, text=True, timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Error("域名绑定命令执行失败，请稍后重试。", 503) from exc
        if result.returncode:
            detail = ""
            for line in result.stderr.splitlines():
                if line.startswith("[edge-stack] ERROR: "):
                    detail = line.removeprefix("[edge-stack] ERROR: ").strip()
            raise Error(detail or "域名绑定失败，请稍后重试。", 400)
        marker = next((line for line in result.stdout.splitlines() if line.startswith("RESTART: ")), "")
        return marker.removeprefix("RESTART: ").split()

    def schedule_restart(self, daemons: list[str]) -> None:
        # Runs only after the console response has been written: restarting
        # Caddy earlier would cut the very connection serving that response.
        if not daemons:
            return
        subprocess.Popen(
            ["sh", "-c", 'sleep 2; exec "$@"', "edge-restart",
             "supervisorctl", "-c", str(configs.SUPERVISOR_CONFIG), "restart", *daemons],
            start_new_session=True,
        )


def diff(before: dict, after: dict) -> list[str]:
    return sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))


def impact(changed: list[str]) -> str:
    names = {"xray": "Xray（VLESS / Trojan / VMess）", "shadowsocks": "Shadowsocks", "hysteria": "Hysteria2", "sing-box": "sing-box（AnyTLS / TUIC）"}
    affected = list(dict.fromkeys(names.get(name, "Hysteria2 入站") for name in changed))
    if not affected:
        return "这次只保存管理配置，不重启代理。"
    return "只应用以下服务的变更：" + "、".join(affected) + "。相关连接可能需要重连。"


def validate(files: dict, changed: list[str]) -> None:
    validators = {"xray": ["xray", "run", "-test", "-config"], "sing-box": ["sing-box", "check", "-c"]}
    for name, args in validators.items():
        if name not in changed or name not in files:
            continue
        path, content = files[name]
        candidate = path.with_name(".manager-candidate.json")
        edge.atomic_write(candidate, content, 0o600)
        try:
            command([*args, str(candidate)], f"{name} 未通过配置校验，现有配置未更改。")
        finally:
            candidate.unlink(missing_ok=True)
