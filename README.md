# EdgeStack

A single-host proxy stack for a Linux VPS. One Compose deployment runs **VLESS REALITY, Shadowsocks 2022 and Hysteria2** as selected, with a private dashboard for links, QR codes and client configuration downloads.

- [中文说明](README.zh-CN.md)
- [Docker Hub one-command deployment and publishing (Chinese)](docs/docker-deploy.zh-CN.md)
- [Native installation for small VPSs (Chinese)](docs/native-deploy.zh-CN.md)
- [2.3 console URL, editable path and upgrade commands (Chinese)](docs/upgrade-2.3.zh-CN.md)
- [2.2 mobile console and protocol catalog (Chinese)](docs/upgrade-2.2.zh-CN.md)
- [EdgeStack 2.0 product and engineering plan (Chinese)](docs/edgestack-2.0.zh-CN.md)

The private console supports ten templates: VLESS REALITY, Trojan TLS, VLESS TLS/WebSocket, VMess TLS/WebSocket, VLESS TLS/XHTTP, Shadowsocks 2022, Shadowsocks AEAD, Hysteria2, AnyTLS, and TUIC v5. It manages inbounds, device credentials, client exports, revocation, and revision rollback. The original node links and subscriptions keep their existing workflow. Per-device HTTPS subscriptions, quotas, and multi-server management are not implemented.

## Deploy on a Linux VPS

For Debian/Ubuntu or Oracle Linux 9+ with systemd, or Alpine 3.22+ with OpenRC, use the [standalone GitHub Release installer](docs/native-deploy.zh-CN.md#github-一键新装); it needs no Git checkout, Node.js, or Docker. From source, run `sudo ./install-native.sh --ip 203.0.113.10` (replace the example address). It downloads verified prebuilt binaries and defaults to VLESS and a private panel. If Docker is already installed, use a prebuilt image instead of building on a 1 GiB VPS.

[Install directly with Docker](docs/docker-deploy.zh-CN.md) using the fixed release tag. With the older 2.0.1 installer, explicitly pass `--panel-access private` on fresh installations; use 2.0.3 or newer on Alpine and Oracle Linux. Use the source-based setup below for existing installations, Nginx/ACME forwarding, or a separate HTTPS subscription listener.

Install Docker Engine 24+ with Compose, Python 3.9+ and iproute2 (including `iproute2-ss` on Alpine). Use a trusted local checkout and the VPS’s local Docker daemon. A NAT or multi-IP VPS can use `--ip` to specify the address advertised in client links; this does not bind services to an address that may not exist on the VPS interface.

```bash
git clone https://github.com/cyprecc/docker-edge-stack.git
cd docker-edge-stack
sudo ./deploy.sh
```

Fresh installations default to **VLESS only**, a **loopback-only panel** on TCP 2087, and **no public subscription**. Host firewall, SSH, sysctl and swap are untouched by default. Installing distro Docker packages requires `--install-docker`.

### Direct IP

```bash
sudo ./deploy.sh --non-interactive --ip 203.0.113.10 --protocols vless
```

Replace the documentation address with your VPS address. Open only the selected proxy ports in the VPS firewall/security group. The private panel does not need a public port or an ACME certificate.

### DNS name and optional HTTPS subscription

Point an A record to the public IPv4. If publishing AAAA, verify IPv6 reachability for the chosen listeners and ACME; the deployer primarily targets IPv4. Pass `--domain` to advertise that name in client links, not to publish the panel. To permit remote subscription updates, explicitly assign a public HTTPS subscription port:

```bash
sudo ./deploy.sh --non-interactive --domain edge.example.com
# Or, to publish HTTPS subscriptions as well:
sudo ./deploy.sh --non-interactive --domain edge.example.com \
  --subscription-port 8443 --email admin@example.com --protocols vless,ss2022
```

The second example additionally needs public TCP 8443 and TCP 80 (ACME HTTP-01). The subscription listener serves only valid tokenized subscriptions, never the dashboard, health endpoint or directory listings. Caddy obtains and renews the certificate.

### Access and import

With a private panel, connect from your computer and open `http://127.0.0.1:2087/mytw`. The original links and subscriptions are still at `/`. Both use the same seven-day browser session. Claim a fresh install with the one-time code from `edge credentials`, then choose a username and password. Existing accounts are retained. Keep plain HTTP inside a tunnel or a trusted, source-restricted network. In the console, change the suffix under **Settings**; the change does not restart the proxy or change its credentials. A URL such as `https://edge.example.com/mytw` needs a domain HTTPS panel on TCP 443. This is opt-in; an upgrade does not take 443 from an existing node.

```bash
ssh -N -L 127.0.0.1:2087:127.0.0.1:2087 USER@203.0.113.10
# Run on the VPS to retrieve the first setup code:
sudo docker compose exec edge-stack edge credentials
```

Find the full catalog in **Inbounds**, including templates that need an additional core. Add cores to an existing one-click install with [`--upgrade --enable-protocols all`](docs/upgrade-2.3.zh-CN.md). For a new Compose install, use `sudo ./deploy.sh --non-interactive --protocols all`. Choose a protocol and port in **Inbounds**, add a device, and open that device’s **Import** page. Open new inbound ports manually. A managed inbound starts listening when its first device is added and stops after the last valid device is revoked. The deployment-managed VLESS inbound can also accept managed devices without opening a new port.

The three original protocols offer links, QR codes and Mihomo provider YAML. SS2022 requires a client with multi-user identity-key support; a native shadowsocks-rust JSON config is available. Hysteria2 supports a native config and a separate server certificate (run the client from their directory). Both that config and the Mihomo provider pin the certificate. Only use a URI with clients that enforce the pin. Re-import after any certificate replacement. Apply restarts only the affected daemon(s), so clients may briefly reconnect without changing credentials. Rolling back a managed version does not reactivate revoked devices. Managed devices are not included in the existing public subscription.

With `vless` enabled, the console also offers Trojan TLS, VLESS/VMess TLS WebSocket, and VLESS TLS/XHTTP (HTTP/2 stream-up). With `singbox` enabled, AnyTLS and TUIC share an on-demand process and export sing-box JSON or Mihomo YAML. For self-signed TLS these defaults pin the certificate or its public key. To enable standard link/QR import, install a certificate and key trusted by the client and matching the advertised node address at `/data/tls/fullchain.pem` and `/data/tls/privkey.pem`, then restart. With `ss2022` enabled, a traditional `chacha20-ietf-poly1305` Shadowsocks template supports one valid device per listener.

On the original export page (`/`):

- Shadowrocket and v2rayN/v2rayNG: import a supported node URI, QR code or Base64 subscription.
- Mihomo/Clash Meta/Verge: download the full YAML profile; do not overwrite existing rules if you want to keep them.
- Quantumult X: download native lines for `[server_local]`; verify your version supports the selected protocol.

Exports include enabled protocols only. Common client versions still need end-to-end verification. Without a public subscription, use a node QR/link or download configuration while logged in; don't share loopback URLs. The original Hysteria2 export skips certificate verification for compatibility. Prefer pinned configurations from the management console for new devices.

### Preflight, ports and existing Nginx

```bash
sudo ./deploy.sh --dry-run --non-interactive --domain edge.example.com \
  --subscription-port 8443 --protocols all
```

Dry-run resolves the plan without installing, stopping services, writing files or printing secrets. Occupied defaults may move; explicit conflicts stop preflight. Existing containers keep running during preflight and image build.

| Purpose | Default | Exposure |
| --- | --- | --- |
| Panel | 2087/TCP | loopback only |
| VLESS | 443/TCP | public when enabled |
| Shadowsocks 2022 | IP 8443 or domain 9443, TCP+UDP | public when enabled |
| Hysteria2 | 443/UDP | public when enabled |
| HTTPS subscriptions | disabled | optional separate TCP port |
| HTTP-01 | 80/TCP | only when public TLS is needed |

If a host Nginx owns port 80, `--nginx auto` can forward only the ACME challenge path to Caddy on loopback (default 8080). If an active virtual host already uses the domain, add `include /etc/nginx/snippets/edge-stack-acme.conf;` inside its HTTP server block as instructed, then rerun. Existing server blocks aren't rewritten. Nginx test/reload failure restores files written by that attempt. Do not expose the loopback backend port.

`--firewall` adds the required rules to existing, active UFW or firewalld and enables the host-side managed-port helper. It does not enable a firewall, reset defaults or allow the private panel port. `--hardening` independently opts into the previous BBR/sysctl, swap, SSH/fail2ban and journald settings. Use `EDGE_SWAP_SIZE=0` to disable swap creation. See `./deploy.sh --help` for all flags.

## Existing installations

Back up and preview first: `sudo ./scripts/backup.sh` and `sudo ./deploy.sh --dry-run --non-interactive`. When legacy runtime data is detected, existing port, protocol, and public panel behavior is preserved unless explicitly changed. Node credentials and certificate data remain persisted.

For a legacy domain panel on TCP 8443, switch to a private panel while preserving the HTTPS subscription URL:

```bash
sudo ./deploy.sh --non-interactive --panel-access private \
  --panel-port 2087 --subscription-port 8443
```

For an old IP-only deployment, omit `--subscription-port` and redistribute downloads, or migrate to HTTPS with a domain. Old access logs are not deleted. If they leaked, rotate the subscription token. Rotating the token does not revoke already-imported node credentials.

## Operations and development

EdgeStack 2.3 adds `edge doctor`: check local processes, listener ownership and certificate dates without contacting the internet, or explicitly measure the server and a selected node’s egress. See the [forwarding and egress guide](docs/network-diagnostics.zh-CN.md). `EDGE_PUBLIC_IP` advertises the ingress address; optional `EDGE_EGRESS_IPV4` binds forwarding to an assigned local IPv4 address. Neither value promises a public NAT address.

```bash
sudo docker compose ps
sudo docker compose logs -f --tail=100 edge-stack
sudo docker compose exec edge-stack edge status
sudo docker compose exec edge-stack edge credentials  # includes the one-time setup code when unclaimed
sudo docker compose exec edge-stack edge links        # includes credentials
sudo ./scripts/backup.sh
sudo ./scripts/upgrade.sh
python3 -m unittest discover -s tests -v
# With Caddy installed:
python3 tests/caddy_smoke.py
```

Legacy credentials are persisted in `data/secrets.json`. Managed inbounds, device credentials and revisions live in `data/management.sqlite3`. Avoid applying console changes during backup. Current backups are unencrypted and should be mode 0600. Only restore trusted backups with `sudo ./scripts/restore.sh /path/to/backup.tar.gz`; an older backup may require revoking devices again. Uninstall preserves data unless `--purge` was requested.

Authenticated SS and Hysteria2 clients (original and managed listeners) are denied loopback, LAN and link-local destinations, including typical cloud metadata endpoints. This changes private-network use. Xray retains its native private-IP policy. Hysteria2 serves a local 404 unless you explicitly configure a masquerade upstream.

CI builds the image and checks Linux startup and listener isolation. GHCR (`ghcr.io/cyprecc/edge-stack`) and Docker Hub (`holliscc/edge-stack`) use the existing amd64/arm64 publication workflow. `--no-build --image IMAGE` requires an image declaring both `io.edgestack.panel-access=1` and `io.edgestack.manager=3`. Use a compatible versioned image to skip building on the VPS.

Listener isolation doesn't make proxy traffic undetectable. Local health is not evidence of reachability on any particular network. See [SECURITY.md](SECURITY.md) for the threat model.

MIT. See [LICENSE](LICENSE).
