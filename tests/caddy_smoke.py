"""Test real Caddy bindings and routes with a temporary, local-only CA."""
import base64
import http.client
import importlib.util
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
spec = importlib.util.spec_from_file_location("edge", MODULE)
edge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(edge)


def free_ports(count):
    sockets = [socket.socket() for _ in range(count)]
    try:
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in sockets]
    finally:
        for sock in sockets:
            sock.close()


def fetch(port, path, *, tls=False, host=None, auth=None, trust=None):
    cls = http.client.HTTPSConnection if tls else http.client.HTTPConnection
    kwargs = {"context": trust} if tls else {}
    address = "127.0.0.1"
    if tls:
        # Caddy chooses its TLS certificate by SNI, so open a local socket
        # while running TLS verification against the documentation hostname.
        address = host
    headers = {"Host": f"{host}:{port}"} if host else {}
    if auth:
        headers["Authorization"] = auth
    with patch("socket.getaddrinfo", side_effect=lambda *a, **k: resolver("127.0.0.1", *a[1:], **k)):
        conn = cls(address, port, timeout=2, **kwargs)
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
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
    password_hash = edge.caddy_hash(secrets["panel_password"])
    with patch.object(edge, "DATA", data):
        rendered = edge.caddy_config(c, password_hash)
    rendered = rendered.replace(edge._acme_tls(c).rstrip(), "    tls internal")
    rendered = rendered.replace("    admin off\n", "    admin off\n    skip_install_trust\n", 1)
    path = data / "Caddyfile"
    path.write_text(rendered)
    (data / "panel/sub").mkdir(parents=True)
    (data / "panel/index.html").write_text("private-panel-smoke")
    (data / f"panel/sub/{token}.txt").write_text("subscription-smoke")
    (data / "secrets.json").write_text("never-public")
    trust_file = data / "caddy/storage/pki/authorities/local/root.crt"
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
            assert fetch(panel, "/")[0] == 401
            auth = "Basic " + base64.b64encode(f"admin:{secrets['panel_password']}".encode()).decode()
            assert fetch(panel, "/", auth=auth) == (200, b"private-panel-smoke")
            assert fetch(panel, f"/sub/{token}.txt")[0] == 401
            assert fetch(panel, f"/sub/{token}.txt", auth=auth) == (200, b"subscription-smoke")
            trust = ssl.create_default_context(cafile=str(trust_file))

            def public(path):
                return fetch(subscription, path, tls=True, host="proxy.example.com", trust=trust)

            for private in ("/", "/index.html", "/healthz", "/manage/", "/secrets.json", "/sub/", "/sub/unknown.txt"):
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
    for line in (data / "caddy.log").read_text().splitlines():
        assert token not in line, "subscription token entered Caddy output"
    print("Caddy loopback, authentication, public subscription and logging smoke test passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="edgestack-caddy-smoke-") as tmp:
        check(Path(tmp))
