import io
import ipaddress
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker/rootfs/usr/local/lib/edge-stack"))

from manager import doctor, doctor_client, egress, exports, store


class DoctorTests(unittest.TestCase):
    def test_reports_owned_sockets_without_claiming_public_reachability(self):
        runtime = {"version": "old", "node_host": "node.invalid", "protocols": ["vless", "ss2022"],
                   "vless_port": 443, "ss_port": 8443, "panel_port": 2087, "panel_access": "private",
                   "uuid": "synthetic-secret-do-not-print", "sub_url": "synthetic-secret-do-not-print"}
        programs = {name: {"state": "RUNNING", "pid": pid} for name, pid in
                    (("xray", 1), ("shadowsocks", 2), ("caddy", 3), ("manager", 4))}
        sockets = {("tcp", 443): [("0.0.0.0", {1})], ("tcp", 8443): [("0.0.0.0", {2})],
                   ("udp", 8443): [("0.0.0.0", {99})], ("tcp", 2087): [("0.0.0.0", {3})]}
        with patch.object(doctor, "services", return_value=programs), patch.object(doctor, "read_listeners", return_value=sockets):
            report = doctor.inspect(runtime, store.empty(), set())
        processes = {p["name"]: p for p in report["processes"]}
        self.assertEqual(processes["xray"]["listeners"][0]["state"], "listening")
        self.assertEqual(processes["shadowsocks"]["listeners"][1]["state"], "unexpected-owner")
        self.assertEqual(processes["caddy"]["listeners"][0]["state"], "not-loopback")
        self.assertEqual(report["public_reachability"], "not-tested")
        self.assertFalse(report["local_checks_ok"])
        self.assertNotIn("synthetic-secret", json.dumps(report))
        self.assertEqual(doctor.socket_status(sockets, "udp", 4443, 2)[0], "missing")
        self.assertEqual(doctor.socket_status({("tcp", 443): [("0.0.0.0", set())]}, "tcp", 443, 1)[0], "owner-unverified")

    def test_native_socket_snapshot_is_parsed_without_inspecting_processes_as_service_user(self):
        sample = 'tcp LISTEN 0 64 127.0.0.1:2087 0.0.0.0:* users:(("caddy",pid=3,fd=8))\n'
        with patch.dict("os.environ", {"EDGE_DOCTOR_SOCKETS_STDIN": "1"}), patch("sys.stdin", io.StringIO(sample)), \
             patch.object(doctor, "capture") as capture:
            result = doctor.read_listeners()
        self.assertEqual(doctor.socket_status(result, "tcp", 2087, 3), ("listening", ["127.0.0.1"]))
        capture.assert_not_called()

    def test_exit_observation_validated_and_geography_not_guessed(self):
        self.assertEqual(doctor.public_address("2001:4860:4860:0:0:0:0:8888", "ipv6"), "2001:4860:4860::8888")
        for value in ("no ip", "127.0.0.1", "169.254.169.254", "100.64.1.1", "203.0.113.10", "224.1.1.1"):
            self.assertIsNone(doctor.public_address(value, "ipv4"))
        self.assertIsNone(doctor.public_address("2001:4860:4860::8888", "ipv4"))
        self.assertIsNone(doctor.public_address("fe80::1%en0", "ipv6"))
        self.assertIsNone(doctor.public_address("ff02::1", "ipv6"))
        with patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "8.8.8.8\n200", "")) as run:
            result = doctor.echo("ipv4", "api.ipify.org", 19876, ("temporary-a", "temporary-b"))
        self.assertEqual(result["ip"], "8.8.8.8")
        args = run.call_args.args[0]
        self.assertIn("socks5h://127.0.0.1:19876", args)
        self.assertNotIn("temporary-", str(args))
        self.assertNotIn("--insecure", args)
        self.assertNotIn("temporary-", json.dumps(result))
        self.assertIn("temporary-b", run.call_args.kwargs["input"])
        with patch.object(doctor.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "8.8.8.8\n403", "")):
            result = doctor.echo("ipv4", "api.ipify.org")
        self.assertEqual(result["http_status"], 403)
        self.assertNotIn("ip", result)

    def test_only_active_credentials_and_original_tls_are_used_for_loopback(self):
        runtime = {"node_host": "node.invalid", "protocols": ["vless"], "vless_port": 443, "sni": "target.invalid",
                   "reality_public": "public-fixture", "short_id": "aabb", "uuid": "base-fixture", "node_tls_pin": "a" * 64}
        state = store.empty()
        inbound = store.add_inbound(state, {"name": "TLS WS", "protocol": "vless-ws", "port": "8443"}, runtime)
        device = store.add_device(state, {"name": "fixture", "inbound": inbound["id"]}, runtime, set())
        with self.assertRaisesRegex(doctor_client.ProbeUnavailable, "revoked"):
            doctor_client.selected(runtime, state, {device["credential"]}, device["id"], None)
        with self.assertRaisesRegex(doctor_client.ProbeUnavailable, "disabled"):
            doctor_client.selected(runtime, state, set(), None, "hysteria2")
        pair = doctor_client.selected(runtime, state, set(), device["id"], None)
        with tempfile.TemporaryDirectory() as tmp:
            cmd, _, client = doctor_client.client(runtime, *pair, 30001, ("account", "temporary-secret"), Path(tmp))
        self.assertEqual(cmd, "xray")
        self.assertEqual(client["inbounds"][0]["listen"], "127.0.0.1")
        self.assertEqual(client["inbounds"][0]["settings"]["auth"], "password")
        out = client["outbounds"][0]
        self.assertEqual(out["settings"]["vnext"][0]["address"], "127.0.0.1")
        self.assertEqual(out["streamSettings"]["wsSettings"]["host"], "node.invalid")
        self.assertEqual(out["streamSettings"]["tlsSettings"], {"serverName": "node.invalid", "pinnedPeerCertSha256": "a" * 64})

    def test_installer_egress_options_are_explicit(self):
        for script in (ROOT / "install-native.sh", ROOT / "docker/rootfs/usr/local/bin/edge-install"):
            with self.subTest(script=script.name):
                help_page = subprocess.run(["bash", str(script), "--help"], capture_output=True, text=True)
                self.assertEqual(help_page.returncode, 0)
                self.assertIn("--egress-ipv4", help_page.stdout)
                rejected = subprocess.run(["bash", str(script), "--egress-ipv4", "not-an-address"], capture_output=True, text=True)
                self.assertNotEqual(rejected.returncode, 0)
                self.assertIn("--egress-ipv4", rejected.stderr)

    def test_source_binding_is_opt_in_and_requires_an_assigned_ipv4(self):
        import edge
        with patch.dict("os.environ", {}, clear=True), patch.object(egress, "interfaces") as assigned:
            self.assertEqual(egress.settings(), "")
            assigned.assert_not_called()
        with patch.dict("os.environ", {"EDGE_EGRESS_IPV4": "10.1.2.3"}), patch.object(egress, "interfaces", return_value={"10.1.2.3"}):
            self.assertEqual(egress.settings(), "10.1.2.3")
        with patch.dict("os.environ", {"EDGE_EGRESS_IPV4": "10.1.2.4"}), patch.object(egress, "interfaces", return_value={"10.1.2.3"}):
            with self.assertRaisesRegex(edge.ConfigError, "not assigned"):
                egress.settings()
        nets = [ipaddress.ip_network(n) for n in egress.ss_native_ipv6_networks()]
        self.assertTrue(any(ipaddress.ip_address("2001:4860::1") in n for n in nets))
        self.assertFalse(any(ipaddress.ip_address("::ffff:8.8.8.8") in n for n in nets))

    def test_orbit_native_tls_exports_preserve_trust_and_dns(self):
        runtime = {"node_host": "node.invalid", "node_tls_pin": "a" * 64, "node_tls_spki": "pin-fixture"}
        for kind in ("vless-ws", "vmess-ws", "trojan"):
            with self.subTest(kind=kind):
                inbound = {"protocol": kind, "port": 8443, "path": "/fixture"}
                device = {"credential": "synthetic-only"}
                spec = json.loads(exports.export_data(runtime, inbound, device, "singbox"))
                out = spec["outbounds"][0]
                self.assertEqual(out["tls"]["certificate_public_key_sha256"], ["pin-fixture"])
                self.assertNotIn("insecure", out["tls"])
                self.assertEqual(spec["route"]["default_domain_resolver"], "system")
                self.assertEqual(out.get("uuid", out.get("password")), device["credential"])
                if kind == "vmess-ws":
                    self.assertEqual(out["security"], "aes-128-gcm")
                self.assertIn("nodecert", exports.available(runtime, inbound))
        self.assertNotIn("singbox", exports.available(runtime, {"protocol": "vless-xhttp"}))
