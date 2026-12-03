"""Test real Caddy bindings and routes with a temporary, local-only CA."""
import http.client
import re
import sys
import threading
from urllib.parse import urlencode
import os
import socket
import ssl
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = Path(os.environ.get("EDGE_TEST_MODULE", ROOT / "docker/rootfs/usr/local/lib/edge-stack/edge.py"))
sys.path.insert(0, str(MODULE.parent))
import edge
from manager import web
from manager.auth import Auth
from manager.service import Manager


def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def fetch(port, path, *, tls=False, host=None, trust=None, cookie="", form=None, capture=None, source=None):
    cls = http.client.HTTPSConnection if tls else http.client.HTTPConnection
    kwargs = {"context": trust} if tls else {}
    if source:
        kwargs["source_address"] = (source, 0)
    address = "127.0.0.1"
    if tls:
        # Caddy chooses its TLS certificate by SNI, so open a local socket
        # while running TLS verification against the documentation hostname.
        address = host
    headers = {"Host": f"{host}:{port}" if port else host} if host else {}
    if cookie:
        headers["Cookie"] = cookie
    if form:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    with patch("socket.getaddrinfo", side_effect=lambda *a, **k: resolver("127.0.0.1", *a[1:], **k)):
        conn = cls(address, port, timeout=2, **kwargs)
        try:
            conn.request("POST" if form else "GET", path, urlencode(form) if form else None, headers=headers)
            response = conn.getresponse()
            if capture is not None:
                capture.update(response.getheaders())
            return response.status, response.read()
        finally:
            conn.close()


resolver = socket.getaddrinfo


def check(data):
    panel, subscription, acme, vless = free_ports(4)
    token = "deadbeef" * 4
    config = {
        "EDGE_DOMAIN": "proxy.example.com",
        "EDGE_PUBLIC_IP": "203.0.113.10",
        "EDGE_PANEL_PORT": str(panel),
        "EDGE_SUBSCRIPTION_PORT": str(subscription),
        "EDGE_CADDY_HTTP_PORT": str(acme),
        "EDGE_NGINX_FORWARD": "1",
        "EDGE_VLESS_PORT": str(vless),
    }
    secrets = {
        "uuid": "not-used", "reality_private": "not-used", "reality_public": "not-used",
        "short_id": "not-used", "sub_token": token, "panel_password": "smoke-test-only",
    }
    # Use Caddy's local CA and never install it system-wide. ACME generation
    # is covered by syntax tests and must be exercised on a real VPS too.
    with patch.object(edge, "DATA", data), patch.dict(os.environ, config, clear=True):
        c = edge.build_config(secrets)
    sock = data / "manager.sock"
    with patch.object(edge, "DATA", data), patch.object(edge, "MANAGER_SOCKET", sock):
        rendered = edge.caddy_config(c, "")
    rendered = rendered.replace(edge._acme_tls(c).rstrip(), "    tls internal")
    rendered = rendered.replace("    admin off\n", "    admin off\n    skip_install_trust\n", 1)
    path = data / "Caddyfile"
    path.write_text(rendered)
    (data / "panel/sub").mkdir(parents=True)
    (data / "panel/index.html").write_text("private-panel-smoke {{CONSOLE_PATH}}")
    (data / f"panel/sub/{token}.txt").write_text("subscription-smoke")
    (data / "secrets.json").write_text("never-public")
    trust_file = data / "caddy/storage/pki/authorities/local/root.crt"
    edge.write_json(data / "runtime.json", c, 0o600)
    auth = Auth(data)
    auth.initialize()
    manager_root = Path("/usr/share/edge-stack/manager")
    if not manager_root.is_dir():
        manager_root = ROOT / "docker/rootfs/usr/share/edge-stack/manager"
    with patch.object(web, "SOCKET", sock), patch.object(web, "WEB_ROOT", manager_root):
        console = web.Console(Manager(data))
    thread = threading.Thread(target=console.serve_forever, daemon=True)
    thread.start()
    with (data / "caddy.log").open("w+") as logs:
        proc = subprocess.Popen(["caddy", "run", "--config", str(path), "--adapter", "caddyfile"],
                                stdout=logs, stderr=logs,
                                env={**os.environ, "HOME": str(data), "XDG_DATA_HOME": str(data)})
        try:
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise RuntimeError("Caddy exited early")
                try:
                    if fetch(panel, "/healthz")[0] == 200 and trust_file.exists():
                        break
                except OSError:
                    pass
                time.sleep(0.2)
            else:
                raise TimeoutError("Caddy did not start")
            assert fetch(panel, "/")[0] == 303
            assert fetch(panel, f"/sub/{token}.txt")[0] == 404
            initial = {}
            assert fetch(panel, "/mytw", capture=initial)[0] == 303 and initial["Location"] == "/mytw/"
            alias = {}
            assert fetch(panel, "/manage/", capture=alias)[0] == 303 and alias["Location"] == "/mytw/"
            _, page = fetch(panel, "/mytw/setup")
            assert b'"/mytw/console.css"' in page
            assert b"minlength" not in page
            csrf = re.search(rb'name="token" value="([0-9a-f]{64})"', page)[1].decode()
            headers = {}
            assert fetch(panel, "/mytw/setup", capture=headers, form={
                "token": csrf, "code": auth.identity()[1], "username": "owner", "password": "x", "confirm": "x",
            })[0] == 303
            assert "Max-Age=604800" in headers["Set-Cookie"] and "HttpOnly" in headers["Set-Cookie"]
            cookie = headers["Set-Cookie"].split(";", 1)[0]
            assert fetch(panel, "/mytw/", cookie=cookie)[0] == 200
            status, body = fetch(panel, "/mytw/inbounds", cookie=cookie)
            assert status == 200 and b"data-wizard" in body and b"AnyTLS" in body
            path_post = "/mytw/panel-path"
            assert fetch(panel, path_post, form={"suffix": "other-door"})[0] == 303
            assert edge.panel_prefix(data) == "/mytw/"
            assert fetch(panel, path_post, cookie=cookie, form={"suffix": "other-door", "token": "0" * 64})[0] == 403
            status, settings = fetch(panel, "/mytw/domain", cookie=cookie)
            assert status == 200
            csrf = re.search(rb'action="/mytw/panel-path"[^>]*><input type="hidden" name="token" value="([0-9a-f]{64})"', settings)[1].decode()
            assert fetch(panel, path_post, cookie=cookie, form={"suffix": "sub", "token": csrf})[0] == 400
            moved = {}
            assert fetch(panel, path_post, cookie=cookie, capture=moved, form={"suffix": "other-door", "token": csrf})[0] == 303
            assert moved["Location"] == "/other-door/domain"
            assert edge.panel_prefix(data) == "/other-door/"
            assert fetch(panel, "/mytw/", cookie=cookie)[0] == 404
            assert fetch(panel, "/manage/", cookie=cookie)[0] == 404
            assert fetch(panel, "/", cookie=cookie) == (200, b"private-panel-smoke /other-door/")
            assert fetch(panel, "/")[0] == 404
            assert fetch(panel, "/other-door/console.css")[0] == 200
            assert fetch(panel, "/other-door/inbounds", cookie=cookie)[0] == 200
            status, settings = fetch(panel, "/other-door/domain", cookie=cookie)
            assert status == 200 and b'"/other-door/panel-path"' in settings
            assert fetch(panel, f"/sub/{token}.txt", cookie=cookie) == (200, b"subscription-smoke")
            trust = ssl.create_default_context(cafile=str(trust_file))

            def public(path):
                return fetch(subscription, path, tls=True, host="proxy.example.com", trust=trust)

            for private in ("/", "/index.html", "/healthz", "/manage/", "/mytw/", "/other-door/", "/secrets.json", "/sub/", "/sub/unknown.txt"):
                assert public(private)[0] == 404, private
            status, body = public(f"/sub/{token}.txt")
            assert status == 200 and body == b"subscription-smoke", (status, body)
            assert fetch(acme, "/", host="proxy.example.com")[0] == 404

            # The chosen source address need not be public; use a local network
            # interface (Docker eth0 in CI), not any external probe.
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))  # obtains an interface; sends no packet
                interface = probe.getsockname()[0]
            if not interface.startswith("127."):
                # Some local firewalls drop both loopback-isolated and public
                # connections to the interface. Verify the socket can be bound
                # there even while its loopback peer is in use.
                for port in (panel, acme):
                    with socket.socket() as probe:
                        probe.bind((interface, port))
                        probe.listen(1)
        except BaseException:
            logs.flush()
            logs.seek(0)
            print(logs.read())
            raise
        finally:
            proc.terminate()
            proc.wait(timeout=8)
            console.shutdown()
            console.server_close()
            thread.join(timeout=2)
    for line in (data / "caddy.log").read_text().splitlines():
        assert token not in line, "subscription token entered Caddy output"
    print("Caddy loopback, authentication, public subscription and logging smoke test passed")


def check_standard_https(data):
    # Run only in the isolated CI image, where TCP 80 and 443 are free.
    domain = "panel.example.com"
    env = {"EDGE_DOMAIN": domain, "EDGE_PUBLIC_IP": "203.0.113.10",
           "EDGE_PANEL_ACCESS": "direct", "EDGE_PANEL_ALLOW": "192.0.2.25"}
    sock = data / "manager.sock"
    with patch.dict(os.environ, env, clear=True), patch.object(edge, "DATA", data), patch.object(edge, "MANAGER_SOCKET", sock):
        config = edge.resolve_settings()
        assert edge.console_url(config) == f"https://{domain}/mytw/" and config["vless_port"] == 2443
        rendered = edge.caddy_config(config, "").replace(edge._acme_tls(config).rstrip(), "    tls internal")
    path = data / "Caddyfile"
    path.write_text(rendered.replace("    admin off\n", "    admin off\n    skip_install_trust\n", 1))
    edge.write_json(data / "runtime.json", config, 0o600)
    auth = Auth(data)
    auth.initialize("owner", "short-test-password")
    with patch.object(web, "SOCKET", sock):
        console = web.Console(Manager(data))
    thread = threading.Thread(target=console.serve_forever, daemon=True)
    thread.start()
    with (data / "caddy.log").open("w+") as logs:
        proc = subprocess.Popen(["caddy", "run", "--config", str(path), "--adapter", "caddyfile"], stdout=logs, stderr=logs)
        try:
            root = data / "caddy/storage/pki/authorities/local/root.crt"
            deadline = time.monotonic() + 12
            while not root.exists() and proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
            ca = ssl.create_default_context(cafile=str(root))
            def https(route, **kwargs):
                return fetch(None, route, tls=True, trust=ca, host=domain, **kwargs)
            headers = {}
            # The root exists before asynchronous issuance of the leaf finishes.
            while True:
                try:
                    status, _ = https("/mytw", capture=headers)
                    break
                except OSError:
                    if time.monotonic() >= deadline or proc.poll() is not None:
                        raise
                    time.sleep(0.1)
            assert status == 303 and headers["Location"] == "/mytw/"
            status, login = https("/mytw/login")
            assert status == 200 and b'"/mytw/console.js"' in login
            token = re.search(rb'name="token" value="([0-9a-f]{64})"', login)[1].decode()
            assert https("/mytw/login", capture=headers, form={"token": token, "username": "owner", "password": "short-test-password"})[0] == 303
            assert "; Secure" in headers["Set-Cookie"]
            assert https("/mytw/login", source="127.0.0.2")[0] == 404
            assert fetch(None, "/mytw", host=domain, capture=headers)[0] == 308
            assert headers["Location"] == f"https://{domain}/mytw"
        except BaseException:
            logs.seek(0)
            print(logs.read())
            raise
        finally:
            proc.terminate()
            proc.wait(timeout=8)
            console.shutdown()
            console.server_close()
            thread.join(timeout=2)
    print("Standard HTTPS 443, portless redirect, secure session and source allowlist passed (local CA)")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="edgestack-caddy-smoke-") as tmp:
        check(Path(tmp))
    if os.environ.get("EDGE_TEST_STANDARD_HTTPS") == "1":
        with tempfile.TemporaryDirectory(prefix="edgestack-https443-") as tmp:
            check_standard_https(Path(tmp))
