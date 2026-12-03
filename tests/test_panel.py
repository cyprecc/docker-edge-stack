import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "docker/rootfs/usr/local/lib/edge-stack/edge.py"
sys.path.insert(0, str(MODULE.parent))
import edge
from manager import configs, store


class PanelDeploymentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="edgestack-panel-")
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name) / "data with spaces"
        self.addCleanup(patch.stopall)
        patch.object(edge, "DATA", self.data).start()
        patch.object(edge, "TEMPLATE", ROOT / "docker/rootfs/usr/share/edge-stack/panel.template.html").start()
        patch.dict(os.environ, {"PATH": os.environ["PATH"], "EDGE_PUBLIC_IP": "203.0.113.10"}, clear=True).start()
        self.token = "abcde12345" * 3
        self.secrets = {
            "uuid": "191cb4b3-d2c5-4acb-97c6-ce8a553fa3a0",
            "reality_private": "test-private",
            "reality_public": "test-public",
            "short_id": "abcdef1234567890",
            "ss_password": base64.b64encode(bytes(16)).decode(),
            "hy2_obfs_password": "test-obfs-1234",
            "hy2_password": "test-hy2-1234",
            "panel_password": "test-only-panel-password",
            "sub_token": self.token,
        }

    def config(self, **env):
        with patch.dict(os.environ, env):
            return edge.build_config(self.secrets)

    def test_panel_and_advertised_node_have_independent_addresses(self):
        c = self.config(EDGE_DOMAIN="edge.example.com", EDGE_NGINX_FORWARD="1")
        self.assertEqual(c["node_host"], "edge.example.com")
        self.assertEqual(c["panel_url"], "http://127.0.0.1:2087/")
        self.assertFalse(c["acme_enabled"])
        self.assertFalse(c["nginx_forward"])
        self.assertIn("@edge.example.com:443?", edge.node_uris(c)[0])
        self.assertNotIn(self.token, edge.runtime_env(c))
        caddy = edge.caddy_config(c, "test-hash")
        self.assertIn("bind 127.0.0.1", caddy)
        self.assertIn("auto_https off", caddy)
        self.assertNotIn("path_regexp", caddy)

    def test_reality_target_follows_sni_without_overriding_an_explicit_backend(self):
        self.assertEqual(self.config(EDGE_SNI="tls.example.org", EDGE_REALITY_DEST="")["reality_dest"], "tls.example.org:443")
        c = self.config(EDGE_SNI="tls.example.org", EDGE_REALITY_DEST="127.0.0.1:9443")
        self.assertEqual(c["reality_dest"], "127.0.0.1:9443")

    def test_public_subscription_does_not_serve_management(self):
        c = self.config(EDGE_DOMAIN="edge.example.com", EDGE_SUBSCRIPTION_PORT="8443",
                        EDGE_NGINX_FORWARD="1", EDGE_ACME_EMAIL="test@example.com",
                        EDGE_ACME_CA="https://example.com/directory")
        self.assertEqual(c["sub_url"], f"https://edge.example.com:8443/sub/{self.token}.txt")
        self.assertEqual(c["panel_url"], "http://127.0.0.1:2087/")
        self.assertEqual(c["caddy_http_port"], 8080)
        caddy = edge.caddy_config(c, "test-hash")
        private, public = caddy.split("https://edge.example.com:8443 {", 1)
        self.assertIn("reverse_proxy unix/", private)
        self.assertIn("/healthz", private)
        self.assertIn("request>uri delete", private)
        self.assertNotIn("basic_auth", public)
        self.assertNotIn("/healthz", public)
        self.assertNotIn("access.log", caddy)
        self.assertIn("path_regexp", public)
        self.assertIn('dir "https://example.com/directory"', public)
        self.assertIn(f'root * "{self.data}/panel/sub"', public)
        self.assertIn("http://edge.example.com:8080 {\n    bind 127.0.0.1", public)
        self.assertNotIn(self.token, caddy)

    def test_direct_ip_requires_sources_and_domain_uses_tls(self):
        with self.assertRaises(edge.ConfigError):
            self.config(EDGE_PANEL_ACCESS="direct", EDGE_PANEL_ALLOW="0.0.0.0/0")
        direct = self.config(EDGE_PANEL_ACCESS="direct", EDGE_PANEL_ALLOW="192.0.2.25")
        self.assertEqual(direct["panel_url"], "http://203.0.113.10:2087/")
        self.assertIn("not remote_ip 127.0.0.1 ::1 192.0.2.25/32", edge.caddy_config(direct, ""))
        direct_ip80 = self.config(EDGE_PANEL_ACCESS="direct", EDGE_PANEL_ALLOW="192.0.2.25", EDGE_PANEL_PORT="80")
        self.assertEqual(edge.console_url(direct_ip80), "http://203.0.113.10/mytw/")
        self.assertFalse(direct_ip80["acme_enabled"])
        domain = self.config(EDGE_PANEL_ACCESS="direct", EDGE_PANEL_ALLOW="192.0.2.25", EDGE_DOMAIN="edge.example.com")
        self.assertEqual(domain["panel_url"], "https://edge.example.com/")
        self.assertEqual(domain["panel_port"], 443)
        self.assertEqual(domain["vless_port"], 2443)
        self.assertEqual(edge.console_url(domain), "https://edge.example.com/mytw/")
        self.assertTrue(domain["acme_enabled"])

    def test_legacy_detection_and_explicit_migration(self):
        self.data.mkdir()
        runtime = self.data / "runtime.json"
        runtime.write_text(json.dumps({"mode": "domain"}))
        c = self.config(EDGE_DOMAIN="edge.example.com")
        self.assertEqual(c["panel_access"], "legacy")
        self.assertEqual(c["panel_url"], "https://edge.example.com:8443/")
        old_url = c["sub_url"]
        migrated = self.config(EDGE_DOMAIN="edge.example.com", EDGE_PANEL_ACCESS="private",
                               EDGE_PANEL_PORT="2087", EDGE_SUBSCRIPTION_PORT="8443")
        self.assertEqual(migrated["sub_url"], old_url)
        self.assertEqual(edge.node_uris(c), edge.node_uris(migrated))
        runtime.write_text(json.dumps({"panel_access": "private"}))
        self.assertEqual(self.config()["panel_access"], "private")
        runtime.write_text(json.dumps({"panel_access": "public", "panel_port": 2443}))
        self.assertEqual(self.config()["panel_url"], "https://203.0.113.10:2443/")
        self.assertEqual(self.config(EDGE_PANEL_ACCESS="private")["panel_url"], "http://127.0.0.1:2087/")

    @unittest.skipUnless(shutil.which("openssl"), "requires OpenSSL")
    def test_public_panel_is_reachable_over_ip_with_node_certificate(self):
        self.data.mkdir()
        c = self.config(EDGE_PANEL_ACCESS="public")
        self.assertEqual(c["panel_access"], "public")
        self.assertEqual(c["panel_port"], 17890)
        self.assertEqual(c["panel_url"], "https://203.0.113.10:17890/")
        self.assertFalse(c["acme_enabled"])
        self.assertTrue(edge.management_enabled(c))
        self.assertTrue(c["public_subscription"] is False)
        edge.configure_node_tls(c, self.data)
        caddy = edge.caddy_config(c, "test-hash")
        self.assertIn("https://:17890 {", caddy)
        self.assertIn(f'tls "{c["node_tls_cert"]}" "{c["node_tls_key"]}"', caddy)
        self.assertIn("remote_ip 127.0.0.1 ::1", caddy)
        self.assertIn("respond /healthz 404", caddy)
        self.assertNotIn("bind 127.0.0.1", caddy)
        self.assertIn("reverse_proxy unix//run/edge-manager/http.sock", caddy)
        self.assertIn("header_up X-Edge-HTTPS 1", caddy)
        self.assertNotIn("basic_auth", caddy)
        self.assertNotIn("path_regexp", caddy)

    @unittest.skipUnless(shutil.which("openssl"), "requires OpenSSL")
    def test_public_panel_with_domain_uses_acme(self):
        self.data.mkdir()
        c = self.config(EDGE_PANEL_ACCESS="public", EDGE_DOMAIN="edge.example.com")
        self.assertEqual(edge.console_url(c), "https://edge.example.com/mytw/")
        self.assertEqual(c["node_host"], "edge.example.com")
        self.assertTrue(c["acme_enabled"])
        self.assertEqual(c["caddy_http_port"], 80)
        edge.configure_node_tls(c, self.data)
        caddy = edge.caddy_config(c, "test-hash")
        self.assertIn("https://edge.example.com:443 {", caddy)
        self.assertIn("issuer acme", caddy)
        self.assertIn("https://:443 {", caddy)
        self.assertIn("tls ", caddy)
        self.assertIn("http_port 80", caddy)
        self.assertIn("auto_https disable_redirects", caddy)

    def test_bound_domain_persists_through_runtime_file(self):
        self.data.mkdir()
        (self.data / "runtime.json").write_text(json.dumps({
            "domain": "bound.example.com", "panel_access": "private", "protocols": ["ss2022"], "ss_port": 8443,
        }))
        c = self.config()
        self.assertEqual(c["domain"], "bound.example.com")
        self.assertEqual(c["mode"], "domain")
        self.assertEqual(c["node_host"], "bound.example.com")
        self.assertEqual(c["ss_port"], 8443)  # Binding a name must not move a live listener.

    def test_public_panel_port_can_be_moved(self):
        c = self.config(EDGE_PANEL_ACCESS="public", EDGE_PANEL_PORT="2443")
        self.assertEqual(c["panel_port"], 2443)
        self.assertEqual(c["panel_url"], "https://203.0.113.10:2443/")

    def test_https_panel_upgrade_validates_443_without_moving_nodes(self):
        self.data.mkdir()
        current = self.config(EDGE_DOMAIN="edge.example.com", EDGE_PANEL_ACCESS="direct",
                              EDGE_PANEL_ALLOW="192.0.2.41", EDGE_PANEL_PORT="2087", EDGE_VLESS_PORT="2443")
        path = self.data / "runtime.json"
        edge.write_json(path, current, 0o600)
        with patch("manager.service.listeners", return_value={("tcp", 2443)}):
            candidate = edge.upgrade_settings("", "443")
            self.assertEqual(candidate["panel_port"], 443)
            self.assertEqual(candidate["vless_port"], 2443)
            self.assertEqual(edge.upgrade_settings("")["panel_port"], 2087)
        with patch("manager.service.listeners", return_value={("tcp", 443)}):
            with self.assertRaisesRegex(edge.ConfigError, "already in use"):
                edge.upgrade_settings("", "443")
        current["vless_port"] = 443
        edge.write_json(path, current, 0o600)
        with patch("manager.service.listeners", return_value=set()):
            with self.assertRaisesRegex(edge.ConfigError, "already in use"):
                edge.upgrade_settings("", "443")
        self.assertEqual(edge.read_json(path)["vless_port"], 443)
        self.assertEqual(edge.read_json(path)["panel_port"], 2087)
        current.update(domain="", acme_enabled=False, caddy_http_port=0)
        edge.write_json(path, current, 0o600)
        with patch("manager.service.listeners", return_value={("tcp", 443)}):
            self.assertEqual(edge.upgrade_settings("", "80")["panel_port"], 80)
        current["panel_access"] = "private"
        edge.write_json(path, current, 0o600)
        with self.assertRaisesRegex(edge.ConfigError, "does not change panel access"):
            edge.upgrade_settings("", "443")

    def test_panel_path_validation_and_cli_url(self):
        self.data.mkdir()
        c = self.config()
        self.assertEqual(edge.console_url(c), "http://127.0.0.1:2087/mytw/")
        self.assertEqual(edge.validate_panel_path("/custom-entry_2/"), "custom-entry_2")
        for slug in ("", "/", "../admin", "a/b", "a?x=1", "%61", "<script>", "sub", "qr", "healthz", "manage", "x" * 49):
            with self.subTest(slug=slug), self.assertRaises(edge.ConfigError):
                edge.validate_panel_path(slug)
        edge.atomic_write(self.data / edge.PANEL_PATH_FILE, "my-admin\n", 0o600)
        self.assertEqual(edge.console_url(c), "http://127.0.0.1:2087/my-admin/")

    def test_ports_are_checked_by_transport(self):
        c = self.config(EDGE_HY2_PORT="2087", EDGE_PROTOCOLS="all")
        self.assertEqual(c["hy2_port"], c["panel_port"])
        for env in (
            {"EDGE_HY2_PORT": "8443", "EDGE_PROTOCOLS": "all"},
            {"EDGE_PANEL_PORT": "443"},
            {"EDGE_SUBSCRIPTION_PORT": "8443"},
            {"EDGE_DOMAIN": "edge.example.com", "EDGE_SUBSCRIPTION_PORT": "2087"},
            {"EDGE_DOMAIN": "edge.example.com", "EDGE_SUBSCRIPTION_PORT": "8443", "EDGE_CADDY_HTTP_PORT": "443"},
            {"EDGE_PANEL_ACCESS": "invalid"},
            {"EDGE_PANEL_ACCESS": "public", "EDGE_DOMAIN": "edge.example.com", "EDGE_SUBSCRIPTION_PORT": "8443"},
        ):
            with self.subTest(env=env), self.assertRaises(edge.ConfigError):
                self.config(**env)

    @unittest.skipUnless(shutil.which("openssl"), "requires OpenSSL")
    def test_existing_hysteria_certificate_is_reused(self):
        cert, key = edge.ensure_cert("edge.example.com", "203.0.113.10", "edge.example.com", self.data)
        expected = (cert.read_bytes(), key.read_bytes())
        edge.ensure_cert("edge.example.com", "203.0.113.10", "edge.example.com", self.data)
        self.assertEqual((cert.read_bytes(), key.read_bytes()), expected)

    def test_exports_only_enabled_protocol_and_remove_stale_files(self):
        def fake_qr(args, **kwargs):
            Path(args[args.index("-o") + 1]).touch()

        with patch.object(edge, "run", side_effect=fake_qr):
            edge.render_panel(self.config(EDGE_PROTOCOLS="all"))
            self.assertTrue((self.data / "panel/qr/vless.png").is_file())
            c = self.config(EDGE_PROTOCOLS="ss2022", EDGE_SS_PORT="443")
            edge.render_panel(c)
        self.assertNotIn("uuid", c)
        self.assertFalse((self.data / "panel/qr/vless.png").exists())
        self.assertFalse((self.data / "links/hy2.txt").exists())
        sub = base64.b64decode((self.data / "links/sub.txt").read_text()).decode().splitlines()
        self.assertEqual(sub, list(edge.node_uris(c)))
        self.assertEqual(len(sub), 1)
        self.assertTrue(sub[0].startswith("ss://"))
        self.assertNotIn("type: vless", edge.clash_yaml(c))
        self.assertNotIn("hysteria2=", edge.qx_lines(c))

    def test_egress_policy_survives_adding_managed_listeners(self):
        c = self.config(EDGE_PROTOCOLS="ss2022,hysteria2")
        state = store.empty()
        acl_path = str(self.data / "shadowsocks/egress.acl")
        before = configs.render(c, state, set(), self.data)
        self.assertEqual(json.loads(before["shadowsocks"][1])["acl"], acl_path)
        for port, kind in enumerate(("ss-aead", "hysteria2"), 30001):
            item = store.add_inbound(state, {"name": kind, "protocol": kind, "port": str(port)}, c)
            store.add_device(state, {"name": "phone", "inbound": item["id"]}, c, set())
        after = configs.render(c, state, set(), self.data)
        multi = json.loads(after["shadowsocks"][1])
        self.assertEqual(len(multi["servers"]), 2)
        self.assertEqual(multi["acl"], acl_path)
        base = json.loads(after["hysteria"][1])
        managed = json.loads(after[configs.name_for_hysteria(item)][1])
        self.assertEqual(base["acl"], managed["acl"])
        self.assertIn('cidr("169.254.0.0/16")', base["acl"]["rules"][0]["match"])
        self.assertNotIn("masquerade", base)
        c["masquerade_url"] = "https://site.example.org/"
        self.assertEqual(json.loads(edge.hysteria_config(c))["masquerade"]["proxy"]["url"], c["masquerade_url"])

    def test_supervisor_only_runs_selected_protocol(self):
        source = ROOT / "docker/rootfs/etc/supervisord.conf"
        template = source.read_text()
        with patch.object(Path, "read_text", return_value=template), patch.object(edge, "atomic_write") as write:
            edge.write_supervisor_config(["ss2022"])
        path, contents, mode = write.call_args.args
        self.assertEqual(path, Path("/run/edge-supervisord.conf"))
        self.assertEqual(mode, 0o600)
        self.assertIn("[program:shadowsocks]", contents)
        self.assertIn("[program:caddy]", contents)
        self.assertIn("[program:logpipe]", contents)
        self.assertIn(f"{self.data}/logs/shadowsocks.log", contents)
        self.assertNotIn("[program:xray]", contents)
        self.assertNotIn("[program:hysteria]", contents)
        self.assertNotIn(f"{self.data}/logs/hysteria.log", contents)

    def test_native_rendering_uses_private_paths_and_no_logpipe(self):
        run_dir = self.data.parent / "run"
        binaries = self.data.parent / "bin"
        c = self.config()
        with (patch.object(edge, "RUN_DIR", run_dir), patch.object(edge, "BIN_DIR", binaries),
              patch.object(edge, "MANAGER_SOCKET", run_dir / "edge-manager/http.sock"),
              patch.dict(os.environ, {"EDGE_LOGPIPE": "0",
                  "EDGE_SUPERVISOR_TEMPLATE": str(ROOT / "docker/rootfs/etc/supervisord.conf")})):
            edge.write_supervisor_config(c["protocols"], manage=True)
            self.assertIn(f'unix/{run_dir}/edge-manager/http.sock', edge.caddy_config(c, "test-hash"))
        text = (run_dir / "edge-supervisord.conf").read_text()
        self.assertIn(f"command={binaries}/xray", text)
        self.assertIn(f"file={run_dir}/supervisor.sock", text)
        self.assertIn(f"directory={self.data}", text)
        self.assertIn("[program:manager]", text)
        self.assertNotIn("[program:logpipe]", text)
        self.assertNotIn("[program:hysteria]", text)

    def test_private_panel_offers_downloads_not_loopback_subscription_to_mobile(self):
        def fake_qr(args, **kwargs):
            Path(args[args.index("-o") + 1]).touch()

        with patch.object(edge, "run", side_effect=fake_qr):
            edge.render_panel(self.config(EDGE_DOMAIN="edge.example.com", EDGE_SUBSCRIPTION_PORT="8443"))
            self.assertTrue((self.data / "panel/qr/sub.png").is_file())
            edge.render_panel(self.config(EDGE_DOMAIN="edge.example.com"))
        panel = (self.data / "panel/index.html").read_text()
        self.assertIn(f'href="/sub/{self.token}.txt"', panel)
        self.assertIn("未开启公开订阅", panel)
        self.assertNotIn("https://edge.example.com:8443/sub/", panel)
        self.assertNotIn("qr/sub.png", panel)
        self.assertFalse((self.data / "panel/qr/sub.png").exists())


class CaddySyntaxTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("caddy"), "requires Caddy binary")
    def test_config_modes_with_real_caddy(self):
        for env in (
            {},
            {"EDGE_PANEL_ACCESS": "public"},
            {"EDGE_PANEL_ACCESS": "direct", "EDGE_PANEL_ALLOW": "192.0.2.25"},
            {"EDGE_PANEL_ACCESS": "direct", "EDGE_PANEL_ALLOW": "192.0.2.25", "EDGE_DOMAIN": "edge.example.com"},
            {"EDGE_PANEL_ACCESS": "public", "EDGE_PANEL_PORT": "2443"},
            {"EDGE_PANEL_ACCESS": "public", "EDGE_DOMAIN": "edge.example.com"},
            {"EDGE_DOMAIN": "edge.example.com", "EDGE_SUBSCRIPTION_PORT": "8443", "EDGE_NGINX_FORWARD": "1"},
            {"EDGE_DOMAIN": "edge.example.com", "EDGE_SUBSCRIPTION_PORT": "8443", "EDGE_ACME_EMAIL": "acme@example.com", "EDGE_ACME_CA": "https://acme-staging-v02.api.letsencrypt.org/directory"},
            {"EDGE_DOMAIN": "edge.example.com", "EDGE_PANEL_ACCESS": "legacy"},
            {"EDGE_PANEL_ACCESS": "legacy"},
        ):
            with self.subTest(env=env), tempfile.TemporaryDirectory(prefix="edgestack caddy ") as tmp, patch.object(edge, "DATA", Path(tmp)):
                with patch.dict(os.environ, {"EDGE_PUBLIC_IP": "203.0.113.10", **env}, clear=True):
                    c = edge.build_config(dict.fromkeys(("uuid", "reality_private", "reality_public", "short_id", "ss_password", "hy2_password", "hy2_obfs_password", "sub_token", "panel_password"), "sample"))
                if c["panel_access"] == "public":
                    edge.configure_node_tls(c, Path(tmp))
                config = Path(tmp) / "Caddyfile"
                config.write_text(edge.caddy_config(c, "$2a$14$7FFSQHBVSp7ZJivUjx9b9.2wR85xXHQNL7QSYJPh0gt1E8TfUqdfK"))
                result = subprocess.run(["caddy", "validate", "--config", str(config), "--adapter", "caddyfile"],
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
