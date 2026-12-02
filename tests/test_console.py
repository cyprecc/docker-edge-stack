import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "docker/rootfs/usr/local/lib/edge-stack"))

from manager import auth, firewall, presets, store
import edge


class ConsoleTests(unittest.TestCase):
    def test_claim_is_single_use_and_sessions_expire_or_revoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            account = auth.Auth(Path(tmp))
            account.initialize()
            owner, code = account.identity()
            self.assertEqual(owner, "")
            with patch.object(auth.time, "time", return_value=100):
                session = account.claim(code, "operator", "a-valid-long-password")
                self.assertTrue(account.active(session))
                self.assertFalse(account.claim(code, "other", "another-password"))
                account.initialize("old", "migration-only")
                self.assertEqual(account.identity(), ("operator", ""))
            with patch.object(auth.time, "time", return_value=100 + auth.TTL):
                self.assertFalse(account.active(session))
            next_session = account.login("operator", "a-valid-long-password")
            self.assertTrue(account.active(next_session))
            account.reset()
            self.assertFalse(account.active(next_session))
            self.assertTrue(account.identity()[1])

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
