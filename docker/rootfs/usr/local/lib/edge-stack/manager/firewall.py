"""Only a desired set of high, active proxy ports crosses the host boundary."""
from __future__ import annotations

import time
from pathlib import Path

import edge
from manager import configs, store

REQUEST = "firewall-request.json"
STATUS = "firewall-status.json"


def publish(data: Path, runtime: dict, state: dict, revoked: set[str]) -> None:
    # Remove deploy-time listeners; manual or initial firewall rules are not ours.
    sockets = configs.program_sockets(runtime, state, revoked)
    managed = set().union(*sockets.values()) - store.reserved_sockets(runtime)
    edge.write_json(data / REQUEST, sorted(f"{port}/{proto}" for proto, port in managed if port >= 1024), 0o600)


def hint(data: Path) -> str:
    try:
        status = edge.read_json(data / STATUS)
    except (edge.ConfigError, OSError):
        return "未安装宿主防火墙助手：新增端口需手动放行。"
    if time.time() - status.get("updated", 0) > 90:
        return "宿主防火墙助手未运行，请检查服务或手动放行。"
    if status.get("error"):
        return "防火墙助手未能同步规则，请检查主机日志和安全组。"
    if not status.get("backend"):
        return "未检测到启用的 UFW 或 firewalld；不会更改其他防火墙。"
    return f"{status['backend']} 助手运行中：实际监听的托管节点（≥1024）会自动放行；云安全组仍需手动配置。"
