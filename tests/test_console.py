import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker/rootfs/usr/local/lib/edge-stack"))

from manager import auth, configs, exports, firewall, presets, store, web
import edge


class ConsoleTests(unittest.TestCase):
    def test_claim_is_single_use_and_sessions_expire_or_revoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            account = auth.Auth(Path(tmp))
            account.initialize()
            owner, code = account.identity()
            self.assertEqual(owner, "")
            with patch.object(auth.time, "time", return_value=100):
                self.assertFalse(account.claim(code, "operator", ""))
                session = account.claim(code, "operator", "短")
                self.assertTrue(account.active(session))
                self.assertFalse(account.claim(code, "other", "another-password"))
                account.initialize("old", "migration-only")
                self.assertEqual(account.identity(), ("operator", ""))
            with patch.object(auth.time, "time", return_value=100 + auth.TTL):
                self.assertFalse(account.active(session))
            next_session = account.login("operator", "短")
            self.assertTrue(account.active(next_session))
            account.reset()
            self.assertFalse(account.active(next_session))
            self.assertTrue(account.identity()[1])

    def test_catalog_distinguishes_enabled_templates_and_available_cores(self):
        templates = store.available_protocols({"protocols": ["vless"]})
        self.assertEqual(len(templates), 5)
        self.assertIn("vless-xhttp", templates)
        self.assertNotIn("hysteria2", templates)
        catalog = web.catalog(templates)
        self.assertIn("5 / 10", catalog)
        self.assertIn("AnyTLS", catalog)
        self.assertIn("--enable-protocols all", catalog)

    def test_upgrade_settings_keep_existing_ports_and_allocate_new_sockets(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(edge, "DATA", Path(tmp)), patch.dict(
            os.environ, {"EDGE_PUBLIC_IP": "192.0.2.1", "EDGE_PROTOCOLS": "all"}, clear=True
        ):
            runtime = edge.resolve_settings(["vless", "hysteria2"])
            edge.write_json(Path(tmp) / "runtime.json", runtime)
            self.assertEqual(edge.upgrade_settings("")["protocols"], ["vless", "hysteria2"])
            with patch("manager.service.listeners", return_value={("tcp", runtime["vless_port"]), ("udp", 8443)}):
                settings = edge.upgrade_settings("all")
                self.assertEqual(settings["protocols"], list(edge.PROTOCOLS))
                self.assertEqual(settings["ss_port"], 8444)
                self.assertEqual(settings["vless_port"], runtime["vless_port"])
                self.assertEqual(settings["hy2_port"], runtime["hy2_port"])
            self.assertEqual(edge.read_json(Path(tmp) / "runtime.json"), runtime | {"subscription_base": list(runtime["subscription_base"])})

    def test_on_demand_singbox_and_pinned_exports(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(edge, "DATA", Path(tmp)), patch.dict(
            os.environ, {"EDGE_PUBLIC_IP": "192.0.2.1"}, clear=True
        ):
            data = Path(tmp)
            runtime = edge.resolve_settings(["singbox"])
            runtime.update(node_tls_cert="/test/cert", node_tls_key="/test/key", node_tls_pin="cert-sha256", node_tls_spki="spki-sha256")
            state = store.empty()
            self.assertEqual(configs.render(runtime, state, set(), data), {})
            for kind in ("anytls", "tuic"):
                inbound = store.add_inbound(state, {"protocol": kind, "name": kind, "port": "9443"}, runtime)
                store.validate_ports(runtime, state)  # TCP and UDP can share a port.
                device = store.add_device(state, {"name": "phone", "inbound": inbound["id"]}, runtime, set())
                client = json.loads(exports.export_data(runtime, inbound, device, "singbox"))["outbounds"][0]
                self.assertEqual(client["tls"]["certificate_public_key_sha256"], ["spki-sha256"])
                self.assertNotIn("link", exports.available(runtime, inbound))
                if kind == "tuic":
                    self.assertFalse(client["zero_rtt_handshake"])
                    self.assertEqual(client["uuid"], device["uuid"])
            files = configs.render(runtime, state, set(), data)
            self.assertEqual(set(files), {"sing-box"})
            config = json.loads(files["sing-box"][1])
            self.assertEqual([i["type"] for i in config["inbounds"]], ["anytls", "tuic"])
            self.assertEqual(configs.program_sockets(runtime, state, set()), {"sing-box": {("tcp", 9443), ("udp", 9443)}})
            self.assertTrue(any(rule.get("action") == "reject" and "169.254.0.0/16" in rule.get("ip_cidr", [])
                                for rule in config["route"]["rules"]))
            revoked = {user["credential"] for user in state["devices"]}
            self.assertNotIn("sing-box", configs.render(runtime, state, revoked, data))

    def test_preset_and_firewall_follow_transport_and_active_device(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"EDGE_PUBLIC_IP": "192.0.2.1"}, clear=True):
            data = Path(tmp)
            with patch.object(edge, "DATA", data):
                runtime = edge.resolve_settings(["vless", "hysteria2"])
            state = store.empty()
            values = presets.recommendations(runtime, state, {("udp", 2443), ("tcp", 8443)})
            self.assertEqual(values["vless"][0], 2443)
            self.assertEqual(values["hysteria2"][0], 8443)
            item = store.add_inbound(state, {"protocol": "vless", "name": "new node", "port": "2443"}, runtime)
            path = data / firewall.REQUEST
            firewall.publish(data, runtime, state, set())
            self.assertEqual(json.loads(path.read_text()), [])
            device = store.add_device(state, {"name": "phone", "inbound": item["id"]}, runtime, set())
            firewall.publish(data, runtime, state, set())
            self.assertEqual(json.loads(path.read_text()), ["2443/tcp"])
            firewall.publish(data, runtime, state, {device["credential"]})
            self.assertEqual(json.loads(path.read_text()), [])
