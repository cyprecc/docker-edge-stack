#!/usr/bin/python3
"""Host-only firewall reconciler. No web socket, Docker API, or shell input."""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["PATH"] = "/usr/sbin:/usr/bin:/sbin:/bin"
REQUEST = "firewall-request.json"
STATUS = "firewall-status.json"
DATA = None
DAEMONS = {"xray", "ssserver", "hysteria", "sing-box"}


def execute(*args, required=True):
    proc = subprocess.run(args, text=True, capture_output=True, timeout=12,
                          env={**os.environ, "LC_ALL": "C"})
    if required and proc.returncode:
        raise RuntimeError(f"{args[0]} exited {proc.returncode}")
    return proc


def read_ports() -> set[str]:
    # The application can write requests, but cannot redirect the root reader to a file/device.
    try:
        fd = os.open(DATA / REQUEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return set()
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("request must be a regular file")
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("request too large")
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) > 40:
        raise ValueError("invalid public port list")
    ports = set()
    for value in values:
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,4}/(?:tcp|udp)", value):
            raise ValueError("invalid port")
        # Low ports are explicitly opened by the operator, not delegated by default.
        if not 1024 <= int(value.split("/")[0]) <= 65535:
            raise ValueError("automatic rules require ports 1024–65535")
        ports.add(value)
    return ports


def backend():
    if shutil.which("ufw") and execute("ufw", "status", required=False).stdout.startswith("Status: active"):
        return "ufw"
    if shutil.which("firewall-cmd") and execute("firewall-cmd", "--state", required=False).stdout.strip() == "running":
        return "firewalld"
    return ""


def context(kind):
    if kind == "ufw":
        return kind, []
    return kind, ["--zone=" + execute("firewall-cmd", "--get-default-zone").stdout.strip()]


def allowed_ports(kind, zone) -> set[str]:
    if kind == "ufw":
        return set(re.findall(r"(?m)^([0-9]+/(?:tcp|udp))\s+ALLOW(?:\s+IN)?\s+Anywhere\b",
                              execute("ufw", "status").stdout))
    return set(execute("firewall-cmd", *zone, "--list-ports").stdout.split())


def permanent_ports(kind, zone) -> set[str]:
    if kind == "firewalld":
        return set(execute("firewall-cmd", "--permanent", *zone, "--list-ports").stdout.split())
    return set()


def live_proxy_ports() -> set[str]:
    def owned(pid: str):
        try:
            process = Path("/proc") / pid
            exe = Path(os.readlink(process / "exe"))
            if exe.name not in DAEMONS:
                return False
            if exe.parent == Path("/opt/edge-stack/bin"):
                return DATA == Path("/var/lib/edge-stack")
            return exe.parent == Path("/usr/local/bin") and os.path.samefile(process / "root/data", DATA)
        except OSError:
            return False

    good, other = set(), set()
    for row in execute("ss", "-H", "-lntup").stdout.splitlines():
        parts = row.split()
        if len(parts) < 5 or parts[0] not in ("tcp", "udp") or ":" not in parts[4]:
            continue
        address, raw = parts[4].rsplit(":", 1)
        port = raw + "/" + parts[0]
        pids = re.findall(r"pid=(\d+)", row)
        if address in ("*", "0.0.0.0", "[::]", "::") and pids and all(owned(pid) for pid in pids):
            good.add(port)
        else:
            other.add(port)
    return good - other


def cleanup(owned) -> None:
    kind = backend()
    for key, ports in owned.items():
        owner, _, zone = key.partition(":")
        if owner != kind:
            continue
        scope = [zone] if zone else []
        protected = permanent_ports(owner, scope)
        for port in ports:
            if port not in protected:
                remove(owner, scope, port)


def add(kind, zone, port):
    if kind == "ufw":
        execute("ufw", "allow", port, "comment", "EdgeStack-managed")
    else:
        execute("firewall-cmd", *zone, "--add-port", port, "--timeout=120s")


def remove(kind, zone, port):
    if kind == "ufw":
        # Delete by exact commented rule instead of a positional index.
        rows = execute("ufw", "show", "added").stdout.splitlines()
        pattern = rf"^ufw allow {re.escape(port)}\s+comment ['\"]?EdgeStack-managed['\"]?$"
        if any(re.fullmatch(pattern, row) for row in rows):
            execute("ufw", "--force", "delete", "allow", port, "comment", "EdgeStack-managed")
    else:
        execute("firewall-cmd", *zone, "--remove-port", port, required=False)


def status_file(value):
    fd, name = tempfile.mkstemp(prefix=".fw-status-", dir=DATA)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(value, file)
            os.fchmod(file.fileno(), 0o644)
        os.replace(tmp, DATA / STATUS)
    finally:
        tmp.unlink(missing_ok=True)


def main():
    global DATA
    DATA = Path(sys.argv[1]).resolve(strict=True)
    state = Path(sys.argv[2])
    owned = json.loads(state.read_text()) if state.exists() else {}
    stopping = False

    def stop(_signal, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    renew_at = {}
    last, heartbeat = None, 0
    while not stopping:
        kind = ""
        try:
            kind = backend()
            requested = read_ports()
            wanted = requested if kind else set()
            if wanted:
                wanted &= live_proxy_ports()
            if kind:
                _, zone = context(kind)
                key = ":".join((kind, *zone))
                before = dict(owned)
                for old in tuple(owned):
                    old_kind, _, old_zone = old.partition(":")
                    if old_kind == kind and old != key:
                        scope = [old_zone] if old_zone else []
                        protected = permanent_ports(kind, scope)
                        for port in owned[old]:
                            if port not in protected:
                                remove(kind, scope, port)
                        del owned[old]
                previous = set(owned.get(key, []))
                protected = permanent_ports(kind, zone) if previous else set()
                previous -= protected
                for port in sorted(previous - wanted):
                    remove(kind, zone, port)
                    previous.remove(port)
                allowed = allowed_ports(kind, zone) if wanted else set()
                renew = time.monotonic() >= renew_at.get(key, 0) and kind == "firewalld"
                for port in sorted(wanted):
                    if renew and port in previous and port in allowed:
                        remove(kind, zone, port)
                        allowed.remove(port)
                    if port not in allowed:
                        add(kind, zone, port)
                        if port not in protected:
                            previous.add(port)
                if renew:
                    renew_at[key] = time.monotonic() + 60
                if previous:
                    owned[key] = sorted(previous)
                else:
                    owned.pop(key, None)
                if owned != before:
                    tmp = state.with_suffix(".tmp")
                    tmp.write_text(json.dumps(owned))
                    tmp.replace(state)
            value = {"backend": kind, "ready": sorted(wanted), "error": ""}
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            value = {"backend": kind, "ready": [], "error": type(exc).__name__}
        now = int(time.time())
        if value != last or now - heartbeat >= 30:
            try:
                status_file(value | {"updated": now})
                last, heartbeat = value, now
            except OSError:
                pass
        if not stopping:
            time.sleep(6)
    try:
        cleanup(owned)
        status_file({"backend": "", "ready": [], "error": "stopped", "updated": 0})
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"EdgeStack firewall shutdown: {exc}", file=sys.stderr)


if __name__ == "__main__":
    os.umask(0o077)
    main()
