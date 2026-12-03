import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class DeployPreflightTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="edgestack-preflight-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "project with spaces"
        self.root.mkdir()
        self.bin = Path(directory.name) / "bin"
        self.bin.mkdir()
        shutil.copy(ROOT / "deploy.sh", self.root)
        for file in (
            "scripts/deploy-ports.sh",
            "scripts/deploy-env.sh",
            "scripts/check-image.sh",
            "docker/rootfs/usr/local/lib/edge-stack/edge.py",
        ):
            target = self.root / file
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / file, target)
        self.env = {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "TEST_ROOT": str(self.root.resolve()),
            "TEST_LISTENERS": "",
            "LC_ALL": "C",
        }
        self.stub("ss", 'printf "%s\\n" "$TEST_LISTENERS"\n')
        self.stub("docker", "exit 1\n")

    def stub(self, name, body):
        path = self.bin / name
        path.write_text("#!/bin/sh\nset -eu\n" + body, encoding="utf-8")
        path.chmod(0o700)

    def plan(self, *flags):
        return subprocess.run(
            ["bash", str(self.root / "deploy.sh"), "--dry-run", "--non-interactive",
             "--ip", "203.0.113.10", *flags],
            capture_output=True, text=True, env=self.env, timeout=10,
        )

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_ip_default_is_private_and_never_prints_password(self):
        plan = self.assert_ok(self.plan("--panel-password", "test-secret-not-in-plan"))
        self.assertIn("http://127.0.0.1:2087/mytw/", plan)
        self.assertIn("private downloads only", plan)
        self.assertNotIn("Hysteria2:", plan)
        self.assertNotIn("Shadowsocks 2022:", plan)
        self.assertRegex(plan, r"host firewall:\s+0")
        self.assertRegex(plan, r"host hardening:\s+0")
        self.assertNotIn("test-secret-not-in-plan", plan)
        self.assertFalse((self.root / ".env").exists())
        self.assertFalse((self.root / "data").exists())

    def test_image_installer_leaves_new_install_defaults_to_runtime(self):
        self.stub("uname", "echo Linux\n")
        self.stub("docker", '''
case "$1 $2" in
  "info --format") echo linux ;;
  "container inspect") exit 1 ;;
  "image inspect") echo 3 ;;
  "run --rm") printf '%s\\n' "$@" ;;
  "run -d"|"exec edge-stack") ;;
  *) exit 99 ;;
esac
''')
        target = self.root / "docker data"
        result = subprocess.run(["bash", str(ROOT / "docker/rootfs/usr/local/bin/edge-install"), "--dir", str(target)],
                                capture_output=True, text=True, env={**self.env, "DOCKER_HOST": "unix:///test"}, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        for override in ("EDGE_PANEL_ACCESS=", "EDGE_PANEL_PORT=", "EDGE_PROTOCOLS="):
            self.assertIn(override, result.stdout.splitlines())
        self.assertRegex(result.stdout, rf"(?m)^{target}/data:/data(:Z)?$")
        self.assertEqual((target / "data").stat().st_mode & 0o777, 0o700)

    def test_upgrade_refuses_a_binding_it_cannot_validate_before_stopping(self):
        self.stub("uname", "echo Linux\n")
        data = self.root / "data"
        data.mkdir()
        self.env["DOCKER_HOST"] = "unix:///test"
        self.env["TEST_DATA"] = str(data)
        self.stub("docker", '''
case "$1 $2" in
  "info --format") echo linux ;;
  "container inspect") ;;
  "image inspect") echo 3 ;;
  "inspect -f")
    case "$3" in
      *com.docker.compose.project*) echo '<no value>' ;;
      *Mounts*) printf '%s\\n' "$TEST_DATA" ;;
      *io.edgestack.manager*) echo 3 ;;
      *Config.Env*) printf '%s\\n' 'EDGE_EGRESS_IPV4=10.1.2.3' ;;
      *) exit 99 ;;
    esac ;;
  "run --rm")
    [ "$*" = "run --rm --network host --cap-drop ALL --security-opt no-new-privileges:true -e EDGE_EGRESS_IPV4=10.1.2.3 --entrypoint python3 image:fixture /usr/local/lib/edge-stack/edge.py egress-preflight" ] || exit 99
    printf 'fixture: egress-preflight reached\\n' >&2; exit 1 ;;
  *) printf 'unexpected mutation\\n' >&2; exit 99 ;;
esac
''')
        result = subprocess.run(["bash", str(ROOT / "docker/rootfs/usr/local/bin/edge-install"),
                                 "--image", "image:fixture", "--upgrade"],
                                capture_output=True, text=True, env=self.env, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("egress-preflight reached", result.stderr)
        self.assertIn("could not validate the egress IPv4", result.stderr)
        self.assertNotIn("unexpected mutation", result.stderr)

    def test_compose_deployer_includes_configured_egress_in_plan(self):
        env = self.root / ".env"
        original = "EDGE_EGRESS_IPV4=10.1.2.3\n"
        env.write_text(original)
        plan = self.assert_ok(self.plan())
        self.assertRegex(plan, r"egress IPv4:\s+10\.1\.2\.3")
        self.assertEqual(env.read_text(), original)

    def test_invalid_password_override_fails_during_preflight(self):
        result = self.plan("--panel-password", "test'secret$only")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot combine a single quote", result.stderr)
        self.assertNotIn("test'secret$only", result.stderr)

    def test_domain_advertisement_does_not_enable_tls_or_nginx(self):
        self.env["TEST_LISTENERS"] = 'tcp LISTEN 0 32 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=77,fd=6))'
        plan = self.assert_ok(self.plan("--domain", "EDGE.Example.Com.", "--skip-dns-check"))
        self.assertIn("edge.example.com:443/tcp", plan)
        self.assertRegex(plan, r"Caddy ACME HTTP:\s+n/a")
        self.assertRegex(plan, r"host Nginx:\s+no")

    def test_direct_domain_defaults_to_443_without_a_url_port(self):
        args = ("--domain", "edge.example.com", "--panel-access", "direct", "--panel-allow", "192.0.2.23", "--skip-dns-check")
        plan = self.assert_ok(self.plan(*args))
        self.assertIn("https://edge.example.com/mytw/", plan)
        self.assertIn("edge.example.com:2443/tcp", plan)
        self.assertNotEqual(self.plan(*args, "--vless-port", "443").returncode, 0)

    def test_existing_panel_and_node_ports_are_preserved_when_unset_in_env(self):
        data = self.root / "data"
        data.mkdir()
        (data / "runtime.json").write_text(json.dumps({"panel_access": "direct", "panel_port": 2087, "vless_port": 443}))
        (data / "panel-path.txt").write_text("custom\n")
        plan = self.assert_ok(self.plan("--domain", "edge.example.com", "--panel-allow", "192.0.2.23", "--skip-dns-check"))
        self.assertIn("https://edge.example.com:2087/custom/", plan)
        self.assertIn("edge.example.com:443/tcp", plan)

    def test_separate_subscription_needs_domain(self):
        result = self.plan("--subscription-port", "8443")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires --domain", result.stderr)

    def test_https_subscription_and_management_use_different_ports(self):
        plan = self.assert_ok(self.plan("--domain", "edge.example.com", "--skip-dns-check",
                                        "--subscription-port", "8443"))
        self.assertIn("public HTTPS on TCP 8443", plan)
        self.assertRegex(plan, r"Caddy ACME HTTP:\s+80")
        self.assertIn("http://127.0.0.1:2087/", plan)
        result = self.plan("--domain", "edge.example.com", "--skip-dns-check",
                           "--subscription-port", "8443", "--panel-port", "8443")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("reserved by another EdgeStack listener", result.stderr)

    def test_legacy_install_is_not_silently_changed(self):
        data = self.root / "data"
        data.mkdir()
        (data / "runtime.json").write_text(json.dumps({"mode": "domain"}))
        (self.root / ".env").write_text("EDGE_DOMAIN=edge.example.com\nEDGE_PANEL_PORT=8443\nEDGE_ENABLE_HARDENING=1\n")
        plan = self.assert_ok(self.plan("--skip-dns-check"))
        self.assertIn("https://edge.example.com:8443/", plan)
        self.assertIn("Hysteria2:", plan)
        self.assertIn("Shadowsocks 2022:", plan)
        self.assertRegex(plan, r"host hardening:\s+0")
        self.assertTrue((data / "runtime.json").exists())

    def test_explicit_ports_are_reserved_before_defaults(self):
        self.env["TEST_LISTENERS"] = 'tcp LISTEN 0 64 [::]:443 [::]:* users:(("httpd",pid=55,fd=4))'
        plan = self.assert_ok(self.plan("--panel-port", "1024", "--protocols", "all"))
        self.assertIn("VLESS REALITY:     203.0.113.10:1025/tcp", plan)
        self.assertIn("Hysteria2:         203.0.113.10:443/udp", plan)

    def test_auto_selections_do_not_conflict_with_one_another(self):
        self.env["TEST_LISTENERS"] = (
            "tcp LISTEN 0 64 0.0.0.0:443 0.0.0.0:*\n"
            "udp UNCONN 0 0 0.0.0.0:443 0.0.0.0:*\n"
            "udp UNCONN 0 0 0.0.0.0:8443 0.0.0.0:*"
        )
        plan = self.assert_ok(self.plan("--protocols", "all"))
        self.assertIn("VLESS REALITY:     203.0.113.10:1024/tcp", plan)
        self.assertIn("Hysteria2:         203.0.113.10:1024/udp", plan)
        self.assertIn("Shadowsocks 2022:  203.0.113.10:8444/tcp+udp", plan)

    def test_port_numbers_normalized_and_out_of_range_rejected(self):
        plan = self.assert_ok(self.plan("--panel-port", "02087", "--hy2-port", "02087", "--protocols", "all"))
        self.assertIn("http://127.0.0.1:2087/", plan)
        self.assertIn("203.0.113.10:2087/udp", plan)
        for port in ("99999", "900000000000", "-1", "1+2"):
            with self.subTest(port=port):
                self.assertNotEqual(self.plan("--panel-port", port).returncode, 0)

    def test_docker_ownership_keeps_live_project_for_plan(self):
        self.stub("docker", '''
case "$*" in
  'container inspect edge-stack') exit 0 ;;
  *working_dir*) printf '%s\\n' "$TEST_ROOT" ;;
  *com.docker.compose.project*) printf 'edge-stack\\n' ;;
  'top edge-stack -eo pid') printf 'PID\\n1000\\n' ;;
  *) exit 99 ;;
esac
''')
        owned = 'tcp LISTEN 0 32 *:443 *:* users:(("xray",pid=1000,fd=4))'
        self.env["TEST_LISTENERS"] = owned
        self.assertIn("203.0.113.10:443/tcp", self.assert_ok(self.plan("--vless-port", "443")))
        self.env["TEST_LISTENERS"] = owned + ',("unrelated",pid=1001,fd=5)'
        self.assertNotEqual(self.plan("--vless-port", "443").returncode, 0)

    def test_omitted_protocol_does_not_reserve_its_port(self):
        plan = self.assert_ok(self.plan("--protocols", "ss2022", "--ss-port", "443"))
        self.assertIn("Shadowsocks 2022:  203.0.113.10:443/tcp+udp", plan)
        self.assertNotIn("VLESS REALITY:", plan)
        self.assertNotIn("Hysteria2:", plan)
        for invalid in ("vless,vless", "vless,", "unknown", ""):
            self.assertNotEqual(self.plan("--protocols", invalid).returncode, 0)

    def test_cannot_preview_invalid_socket_probe(self):
        self.stub("ss", "exit 1\n")
        result = self.plan()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not inspect host TCP/UDP listeners", result.stderr)

    def test_nginx_plan_never_writes_files(self):
        self.env["TEST_LISTENERS"] = 'tcp LISTEN 0 32 *:80 *:* users:(("nginx",pid=77,fd=6))'
        nginx_file = self.root / "site.conf"
        nginx_file.write_text("server {\n    server_name\n        edge.example.com;\n}\n")
        self.env["TEST_NGINX_CONFIG"] = str(nginx_file)
        self.stub("pgrep", '[ "$*" = "-x nginx" ]\n')
        self.stub("nginx", '''
[ "$*" = "-T" ]
printf '# configuration file %s:\\n' "$TEST_NGINX_CONFIG"
cat "$TEST_NGINX_CONFIG"
''')
        result = self.plan("--domain", "edge.example.com", "--skip-dns-check", "--subscription-port", "8443")
        plan = self.assert_ok(result)
        self.assertRegex(plan, r"host Nginx:\s+forward")
        self.assertIn("Caddy ACME HTTP:   8080", plan)
        self.assertIn("existing :80 server block", result.stderr)
        self.assertFalse((self.root / ".env").exists())


if __name__ == "__main__":
    unittest.main()
