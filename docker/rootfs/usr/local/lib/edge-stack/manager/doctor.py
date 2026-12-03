"""Operator diagnostics. Local by default; never repairs, restarts or exports secrets."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sqlite3
import ssl
import subprocess
import sys
import time
from pathlib import Path

import edge
from manager import configs, egress, store

PROGRAM = re.compile(r"^(?:caddy|manager|xray|shadowsocks|hysteria|hy2-[0-9a-f]+|sing-box)$")
EXIT_SOURCES = {"ipv4": ("api.ipify.org", "ipv4.icanhazip.com"), "ipv6": ("api6.ipify.org", "ipv6.icanhazip.com")}


def capture(args: list[str], timeout: int = 5) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def services() -> dict:
    # Some Supervisor versions exit nonzero if just one service is failed.
    result = capture(["supervisorctl", "-c", configs.SUPERVISOR_CONFIG, "status"])
    parsed = {}
    for line in (result.stdout if result else "").splitlines():
        parts = line.split(maxsplit=2)
        if len(parts) < 2 or not PROGRAM.fullmatch(parts[0]) or not re.fullmatch(r"[A-Z]+", parts[1]):
            continue
        match = re.search(r"\bpid ([0-9]+)\b", parts[2] if len(parts) > 2 else "")
        parsed[parts[0]] = {"state": parts[1], "pid": int(match[1]) if match else None}
    return parsed


def read_listeners() -> dict | None:
    if os.environ.get("EDGE_DOCTOR_SOCKETS_STDIN") == "1":
        output = sys.stdin.read()
    else:
        result = capture(["ss", "-H", "-lntup"], 3)
        if result is None or result.returncode:
            return None
        output = result.stdout
    sockets = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 6 or parts[0] not in {"tcp", "udp"}:
            continue
        host, sep, port = parts[4].rpartition(":")
        if sep and port.isdecimal():
            owners = {int(pid) for pid in re.findall(r"\bpid=(\d+)", line)}
            sockets.setdefault((parts[0], int(port)), []).append((host.strip("[]"), owners))
    return sockets


def socket_status(sockets: dict | None, network: str, port: int, owner: int | None) -> tuple[str, list[str]]:
    if sockets is None:
        return "unknown", []
    rows = sockets.get((network, port), [])
    if not rows:
        return "missing", []
    addresses = sorted({host for host, _ in rows})
    if owner is None:
        return "owner-unverified", addresses
    if any(pids and pids != {owner} for _, pids in rows):
        return "unexpected-owner", addresses
    if any(not pids for _, pids in rows):
        return "owner-unverified", addresses
    return "listening", addresses


def certificate(path: str | None, label: str, fingerprint: str | None = None) -> dict | None:
    if not path:
        return None
    result = capture(["openssl", "x509", "-in", path, "-noout", "-enddate", "-fingerprint", "-sha256"], 3)
    if result is None or result.returncode:
        return {"name": label, "state": "unreadable"}
    dates = re.search(r"^notAfter=(.+)$", result.stdout, re.MULTILINE)
    pin = re.search(r"Fingerprint=([0-9A-Fa-f:]+)", result.stdout)
    try:
        expires = ssl.cert_time_to_seconds(dates[1]) if dates else None
    except (ValueError, OverflowError):
        expires = None
    if expires is None:
        return {"name": label, "state": "unreadable"}
    now = time.time()
    state = "expired" if expires <= now else "expires-soon" if expires <= now + 30 * 86400 else "valid-dates"
    if fingerprint and (not pin or pin[1].replace(":", "").lower() != fingerprint):
        state = "pin-changed-on-disk"  # a file observation; not a claim about the served cert
    return {"name": label, "state": state, "not_after": dates[1]}


def inspect(runtime: dict, state: dict, revoked: set[str]) -> dict:
    running = services()
    sockets = read_listeners()
    expected = configs.program_sockets(runtime, state, revoked)
    expected["caddy"] = {("tcp", runtime["panel_port"])}
    if runtime.get("subscription_port"):
        expected["caddy"].add(("tcp", runtime["subscription_port"]))
    if edge.management_enabled(runtime):
        expected["manager"] = set()
    processes = []
    for name, pairs in expected.items():
        current = running.get(name, {})
        entry = {"name": name, "state": current.get("state", "unknown"), "listeners": []}
        for transport, port in sorted(pairs):
            status, addresses = socket_status(sockets, transport, port, current.get("pid"))
            if name == "caddy" and port == runtime["panel_port"] and runtime["panel_access"] == "private" and addresses:
                if any(host not in {"127.0.0.1", "::1"} for host in addresses):
                    status = "not-loopback"
            entry["listeners"].append({"transport": transport, "port": port, "state": status, "bind": addresses})
        processes.append(entry)
    certs = [item for item in (
        certificate(runtime.get("node_tls_cert"), "节点 TLS", runtime.get("node_tls_pin")),
        certificate(runtime.get("cert_path"), "Hysteria2", runtime.get("hy2_cert_pin")),
    ) if item is not None]
    source = runtime.get("egress_ipv4") or None
    source_state = "system-route"
    if source:
        try:
            source_state = "assigned" if source in egress.interfaces() else "missing"
        except (OSError, ValueError, subprocess.SubprocessError):
            source_state = "unverified"
    local = (all(p["state"] == "RUNNING" and all(s["state"] == "listening" for s in p["listeners"]) for p in processes)
             and all(cert["state"] not in {"unreadable", "expired", "pin-changed-on-disk"} for cert in certs)
             and source_state in {"system-route", "assigned"})
    return {"version": edge.VERSION, "runtime_version": runtime.get("version"), "checked_at": int(time.time()),
            "advertised_ingress": runtime["node_host"],
            "configured_protocols": list(runtime["protocols"]), "panel_access": runtime["panel_access"],
            "configured_egress_source_ipv4": source, "egress_source_state": source_state,
            "local_checks_ok": local, "processes": processes, "certificates": certs,
            "public_reachability": "not-tested", "application_udp": "not-tested"}


def public_address(value: str, family: str) -> str | None:
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    if address.version != (4 if family == "ipv4" else 6) or not address.is_global or address.is_multicast or address.is_reserved:
        return None
    if address.version == 6 and (address.scope_id is not None or address.ipv4_mapped is not None):
        return None
    return str(address)


def echo(family: str, source: str, proxy_port: int | None = None, credentials: tuple[str, str] | None = None) -> dict:
    # Userinfo only via stdin, never process arguments or status output. No redirects,
    # TLS bypass, inherited .curlrc, user-selected URLs or NO_PROXY fallback.
    args = ["curl", "-q", "--silent", "--connect-timeout", "4", "--max-time", "6", "--max-filesize", "256", "--write-out", "\n%{http_code}"]
    if proxy_port is None:
        args += ["--noproxy", "*", "--proxy", ""]
        stdin = None
    else:
        args += ["--noproxy", "", "--proxy", f"socks5h://127.0.0.1:{proxy_port}", "--config", "-"]
        stdin = f'proxy-user = "{credentials[0]}:{credentials[1]}"\n' if credentials else ""
    try:
        reply = subprocess.run([*args, f"https://{source}/"], input=stdin, capture_output=True, text=True, timeout=7)
    except (OSError, subprocess.TimeoutExpired):
        return {"family": family, "source": source, "state": "unavailable"}
    value, _, status = reply.stdout.rpartition("\n")
    address = public_address(value, family) if reply.returncode == 0 and status == "200" else None
    failure = {5: "proxy-dns", 6: "target-dns", 7: "connect-failed", 28: "timeout", 35: "tls-error",
               51: "tls-error", 60: "tls-error", 67: "proxy-authentication", 97: "socks-handshake-or-connect"}
    result = {"family": family, "source": source, "state": "observed" if address else "not-observed"}
    if address:
        result["ip"] = address
    elif status.isdecimal() and 100 <= int(status) <= 599:
        result["http_status"] = int(status)
    if reply.returncode:
        result["curl_status"] = reply.returncode
        result["reason"] = failure.get(reply.returncode, "transport-error")
    elif not address:
        result["reason"] = "unexpected-response"
    return result


def survey(proxy_port: int | None = None, credentials: tuple[str, str] | None = None) -> dict:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        work = [pool.submit(echo, family, source, proxy_port, credentials)
                for family, hosts in EXIT_SOURCES.items() for source in hosts]
        evidence = [item.result() for item in work]
    agreement = {}
    for family in EXIT_SOURCES:
        results = [r["ip"] for r in evidence if r["family"] == family and "ip" in r]
        agreement[family] = "not-observed" if not results else "single-source" if len(results) == 1 else "matching" if len(set(results)) == 1 else "differing"
    return {"state": "forwarded" if proxy_port is not None and any("ip" in row for row in evidence)
            else "observed" if any("ip" in row for row in evidence) else "not-observed",
            "observations": evidence, "agreement": agreement}


def display(report: dict) -> None:
    print(f"EdgeStack {report['version']} · 节点公布入口：{report['advertised_ingress']}（不是出口 IP）")
    source = report["configured_egress_source_ipv4"]
    print(f"转发出站：指定本机 IPv4 {source} ({report['egress_source_state']})，禁用 IPv6 出站（公网地址仍由 NAT 决定）" if source else "转发出站：跟随 VPS 系统路由")
    for process in report["processes"]:
        print(f"  {process['name']}: {process['state']}")
        for listener in process["listeners"]:
            print(f"    {listener['transport'].upper()} {listener['port']}: {listener['state']} {' '.join(listener['bind'])}")
    for cert in report["certificates"]:
        print(f"  {cert['name']}: {cert['state']} {cert.get('not_after', '')}")
    for key, label in (("host_egress", "VPS 无显式代理"), ("node_egress", "经选定节点（本机回环发起）")):
        if result := report.get(key):
            print(f"{label}: {result['state']}")
            for item in result.get("observations", []):
                detail = f" · HTTP {item['http_status']}" if 'http_status' in item and 'ip' not in item else ""
                if "reason" in item:
                    detail += f" · {item['reason']}"
                print(f"  {item['family']} {item['source']}: {item.get('ip', item['state'])}{detail}")
            for family, agreement in result.get("agreement", {}).items():
                print(f"  {family}: {agreement}")
    print("未测试从客户端公网到 VPS 的入站可达性或应用 UDP；本机监听/转发不能替代这两项。")


def main(argv: list[str], data: Path) -> int:
    parser = argparse.ArgumentParser(prog="edge doctor", description="只读检查 EdgeStack；仅显式要求时访问固定的 HTTPS IP 回显服务。")
    parser.add_argument("--json", action="store_true", help="输出不含凭据的 JSON")
    parser.add_argument("--egress", action="store_true", help="测 VPS 无显式代理的公网出口")
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--device", metavar="ID", help="用托管设备凭据在回环测试其入站与 TCP 出口")
    selection.add_argument("--base", choices=tuple(store.DEPLOYMENT_PORTS), help="在回环检查传统部署节点")
    args = parser.parse_args(argv)
    try:
        runtime = edge.read_json(data / "runtime.json")
        state, revoked = store.existing_state(data / store.FILENAME)
        report = inspect(runtime, state, revoked)
        if args.egress:
            report["host_egress"] = survey()
        if args.device or args.base:
            from manager import doctor_client
            try:
                item = doctor_client.selected(runtime, state, revoked, args.device, args.base)
                report["node_egress"] = doctor_client.probe(runtime, *item)
            except doctor_client.ProbeUnavailable as exc:
                report["node_egress"] = {"state": str(exc)}
    except (OSError, ValueError, KeyError, sqlite3.Error, store.Error):
        print("无法读取运行配置或托管状态；请先确认服务已启动。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        display(report)
    verified = ((not args.egress or report["host_egress"]["state"] == "observed")
                and (not (args.device or args.base) or report["node_egress"]["state"] == "forwarded"))
    return 0 if report["local_checks_ok"] and verified else 1
