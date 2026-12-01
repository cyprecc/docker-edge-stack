# EdgeStack

One container, three proxy transports, one private panel.

EdgeStack packages **Xray VLESS REALITY**, **Shadowsocks 2022**, **Hysteria2**
and **Caddy** into a single host-network container. A host-side `deploy.sh`
handles the parts that should not live inside a container: port checks, optional
BBR/sysctl/swap/firewall/fail2ban hardening, and host-Nginx ACME forwarding.

It is designed for a fresh VPS and for hosts where Nginx already owns port 80.
No live IP address, domain or credential is committed to this repository.

> Chinese documentation: [README.zh-CN.md](README.zh-CN.md)

## Features

- **One-command deployment** for domain + automatic HTTPS, or IP + HTTP.
- **VLESS REALITY** on TCP, **SS2022** on TCP+UDP, **Hysteria2** on UDP.
- Public panel with share links, QR codes, Base64 subscription, Clash Meta YAML
  and Quantumult X native lines.
- **Caddy** issues and renews the panel certificate with ACME HTTP-01.
- **Host-Nginx compatible**: if Nginx owns port 80, deploy.sh creates an ACME
  forwarding snippet and keeps Caddy's HTTP listener on port 8080, which is
  never opened in the host firewall.
- **Idempotent host hardening**: BBR/fq, sysctl tuning, optional swap, UFW or
  firewalld, fail2ban, SSH limits and journald limits. SSH password login is
  never disabled unless an authorized key already exists and you opt in.
- Multi-arch image for `linux/amd64` and `linux/arm64`; pinned upstream binaries
  verified with SHA-256 during the build.
- Persistence in `./data`; secrets generated once and reused.
- Healthcheck, backup/restore, upgrade and uninstall scripts.
- GitHub Actions for CI and multi-arch publishing to GHCR (Docker Hub optional).

## Architecture

```text
host :443/tcp  ── Xray VLESS REALITY ─┐
host :443/udp  ── Hysteria2            │
host :9443/*   ── Shadowsocks 2022     ├─ EdgeStack container (network_mode: host)
host :8443/tcp ── Caddy panel (TLS)   │   /data: secrets, certs, panel, links
host :80/tcp   ── Caddy ACME HTTP-01   ┘
                     │
                     └─ if Nginx owns :80:
                        Nginx :80 → 127.0.0.1:8080 (/.well-known/acme-challenge/)
```

The container runs Xray, `ssserver`, Hysteria2, Caddy and supervisord. It binds
the host network directly, so the ports in `.env` are the real host ports.

## Ports

| Purpose | Domain mode default | IP mode default | Protocol |
| --- | --- | --- | --- |
| Panel | `8443` | `2087` | TCP |
| VLESS REALITY | `443` | `443` | TCP |
| Shadowsocks 2022 | `9443` | `8443` | TCP + UDP |
| Hysteria2 | `443` | `443` | UDP |
| Caddy ACME | `80` (or `8080` behind Nginx) | n/a | TCP |

Domain mode uses `https://DOMAIN:8443/`; IP mode uses `http://IP:2087/`.
All ports are configurable. If a default is occupied, deploy.sh either
auto-selects a free port (when the value came from a default) or stops with the
owning process shown (when you pinned it explicitly).

## Requirements

- Linux VPS with root access (tested on Debian/Ubuntu; systemd assumed for the
  full hardening path).
- Docker Engine 24+ and Docker Compose v2. `deploy.sh --install-docker` can
  install them.
- Public IPv4 (IPv6-only hosts need manual configuration).
- Domain mode: an A record for the panel domain pointing at the server. With
  the default ports, allow inbound TCP 80 (ACME), TCP 8443 (panel), TCP 443
  (VLESS), TCP+UDP 9443 (SS2022) and UDP 443 (Hysteria2). deploy.sh opens the
  configured ports in UFW/firewalld. If Nginx owns 80, see below.
- IP mode: with the default ports, allow inbound TCP 2087, TCP 443, TCP+UDP
  8443 and UDP 443. The panel is HTTP only.

## Quick start

```bash
git clone https://github.com/OWNER/edge-stack.git
cd edge-stack
sudo ./deploy.sh
```

The interactive flow asks for:

1. domain (leave empty for IP mode),
2. ACME email (domain mode),
3. public IP confirmation,
4. panel and node ports,
5. panel password (blank = generated),
6. whether to apply host hardening.

At the end it prints the panel URL, credentials and all share links. The
`.env` file (mode 0600) and `data/` directory contain live credentials.

### Domain mode

```bash
sudo ./deploy.sh \
  --domain edge.example.com \
  --email admin@example.com
```

DNS must already point `edge.example.com` at the server. Caddy obtains a
Let's Encrypt certificate with HTTP-01 on port 80. The certificate is stored
under `data/caddy/storage/` and renewed automatically.

### IP mode

```bash
sudo ./deploy.sh --domain "" --panel-port 2087
```

The panel is plain HTTP. Prefer an SSH tunnel for administration:

```bash
ssh -L 2087:127.0.0.1:2087 root@203.0.113.10
# then open http://127.0.0.1:2087/
```

### Host Nginx already uses port 80

```bash
sudo ./deploy.sh --domain edge.example.com --nginx auto
```

When Nginx owns port 80, deploy.sh:

1. sets Caddy's ACME HTTP listener to port `8080` (auto-selects another free
   port if 8080 is busy; Nginx proxies to `127.0.0.1:8080`),
2. writes `/etc/nginx/snippets/edge-stack-acme.conf`,
3. creates `/etc/nginx/conf.d/00-edge-stack-acme.conf` if no existing server
   block uses the domain,
4. runs `nginx -t`, reloads Nginx and starts the container.

If the domain is already referenced by another Nginx server block, deploy.sh
will not silently hijack it. It writes the snippet and asks you to add:

```nginx
include /etc/nginx/snippets/edge-stack-acme.conf;
```

inside that `server { }` block, then rerun. `--nginx-force` creates a dedicated
`:80` block anyway (for a domain dedicated to the panel).

Caddy still owns the certificate and renewal. Nginx only forwards the ACME
path. The panel itself is served by Caddy on `https://DOMAIN:8443/`.

## What deploy.sh does

1. Validates domain, IP, port ranges, password length and TCP/UDP conflicts.
2. Stops an existing `edge-stack` container before probing ports.
3. Detects Nginx on port 80 and configures forwarding if needed.
4. Writes `.env` with mode 0600; generates UUID, SS2022 password, Hysteria2
   password/obfs password, subscription token and panel password when missing.
5. Applies host hardening unless `--no-hardening` is set.
6. Builds the image and starts the container with `network_mode: host`.
7. Waits for the health endpoint and prints the panel and node links.

Useful flags:

```text
--non-interactive  use flags/.env/defaults without prompts
--reconfigure      prompt again using current .env values
--caddy-port PORT  Caddy ACME HTTP port (80, or 8080 behind Nginx)
--no-hardening     only open firewall ports, skip sysctl/swap/fail2ban/SSH
--install-docker   install Docker when missing
--image IMAGE      use a published image instead of building
--no-build         do not rebuild; pull/use EDGE_IMAGE
--staging          use Let's Encrypt staging (testing)
--dry-run          print the resolved plan without changing anything
--help             full list
```

## Panel and clients

The panel shows one card per protocol with a copy button, QR code, subscription
URL, Clash Meta YAML and Quantumult X native lines.

| Client | Import |
| --- | --- |
| Shadowrocket | subscription `.txt`, or individual node QR |
| Clash Meta / Verge / Stash | `sub/<token>.yaml` |
| Quantumult X | native `sub/<token>.qx.txt` lines in `[server_local]` |

Quantumult X versions: SS2022 needs 1.5.1+, VLESS REALITY 1.5.5+, Hysteria2
1.9.0 beta+. Hysteria2 uses a generated self-signed certificate, so links and
Clash YAML set `insecure=1` / `skip-cert-verify: true`.

The subscription token is a password. Do not forward it. To rotate it, change
`EDGE_SUB_TOKEN` in `.env` and recreate the container.

## Operations

```bash
docker compose ps
docker compose logs -f --tail=100 edge-stack
docker compose exec edge-stack edge status
docker compose exec edge-stack edge credentials
docker compose exec edge-stack edge links
docker compose exec edge-stack edge rebuild
docker compose exec edge-stack edge restart
```

`edge credentials` prints the panel password. Treat terminal scrollback and
shell history as sensitive.

### Rotation

1. `sudo ./scripts/backup.sh`
2. Edit the relevant value in `.env`. To regenerate a node secret instead,
   remove its key from `data/secrets.json` and set the `.env` value to empty.
   REALITY private/public must be a pair.
3. `docker compose up -d --force-recreate`
4. Re-import the subscription on clients.

The generated values are persisted in `/data/secrets.json` and `.env`, so a
normal restart does not rotate them.

## Host hardening

`scripts/harden.sh --enable` (called by deploy.sh) manages:

- `/etc/sysctl.d/99-edge-stack.conf`: BBR/fq when supported, TCP buffers,
  syncookies, redirect/source-route hardening.
- `/swapfile` and an fstab entry when no swap is active; `EDGE_SWAP_SIZE=0`
  disables it.
- UFW (or active firewalld): default deny inbound, allow SSH, panel, VLESS,
  SS2022 TCP+UDP, Hysteria2 UDP, and 80/443 in domain mode.
- fail2ban SSH jail with systemd backend.
- SSH limits (`MaxAuthTries`, keepalive, no X11) without touching password
  authentication.
- journald size limits.

Password authentication is only disabled when **all** of these are true:

- `/root/.ssh/authorized_keys` contains a usable key,
- `EDGE_SSH_DISABLE_PASSWORD=1` is set,
- `sshd -t` accepts the generated config.

The script never resets UFW, never removes pre-existing rules, and is
idempotent. `--status` shows the current state; `--revert` removes managed files
and the EdgeStack swapfile but keeps packages and firewall rules.

## Backup, restore, upgrade, uninstall

```bash
sudo ./scripts/backup.sh
sudo ./scripts/restore.sh /root/edge-stack/backups/edge-stack-YYYYmmdd-HHMMSS.tar.gz
sudo ./scripts/upgrade.sh
sudo ./scripts/uninstall.sh
sudo ./scripts/uninstall.sh --purge --remove-nginx --remove-hardening
```

Backups include `.env` and `data/`, including node passwords, the panel
password, subscriptions and Caddy's certificate storage. They exclude logs.
Keep them mode 0600 and off the public internet.

`uninstall.sh` removes the container but keeps the source, backups and host
hardening by default. `--purge` permanently deletes `.env` and `data/`.

## Security notes

- Domain mode is strongly recommended. IP mode exposes the panel over HTTP.
- The panel uses Basic Auth; Caddy adds CSP, no-sniff, no-referrer and
  no-store headers.
- The container runs as root inside, but Compose drops all capabilities except
  `NET_BIND_SERVICE` and sets `no-new-privileges`.
- `data/` and `.env` contain live credentials. Never commit them.
- The default REALITY camouflage target is `www.quadranet.com:443`, a
  non-CDN TLS 1.3 + HTTP/2 site. Verify reachability and consistency before
  production, or pass `--sni` and `--dest` to use your own target.
- This is a single-operator stack, not a multi-tenant panel.

See [SECURITY.md](SECURITY.md) for reporting and the threat model.

## Develop and test locally

```bash
python3 -m py_compile docker/rootfs/usr/local/lib/edge-stack/edge.py
bash -n deploy.sh
for f in scripts/*.sh; do bash -n "$f"; done

docker build -t edge-stack:local .
docker run --rm \
  -e EDGE_PUBLIC_IP=203.0.113.10 \
  -e EDGE_PANEL_PORT=12087 \
  -e EDGE_VLESS_PORT=2443 \
  -e EDGE_SS_PORT=28443 \
  -e EDGE_HY2_PORT=2443 \
  -e EDGE_PANEL_PASSWORD=test-password-1234 \
  edge-stack:local python3 /usr/local/lib/edge-stack/edge.py bootstrap
```

The CI workflow runs syntax checks, ShellCheck (errors), builds the image, and
renders/validates both IP-mode and domain-mode configurations with reserved
documentation addresses.

To test a live container without touching the default ports, use alternate
ports and an IP-mode `.env`, for example panel `12087`, VLESS `2443`, SS
`28443`, HY2 `2443/udp`.

## Publish

### GitHub + GHCR

1. Create a repository and push this project.
2. Replace `OWNER` references in docs/compose with your GitHub owner.
3. The `publish` workflow builds `linux/amd64` + `linux/arm64` on pushes to
   `main` and tags matching `v*`, pushing to
   `ghcr.io/<lowercase-owner>/edge-stack`.
4. Make the GHCR package public in the package settings if you want anonymous
   pulls.

Tag a release:

```bash
git tag v1.0.0
git push origin v1.0.0
```

### Docker Hub (optional)

Add repository secrets:

- `DOCKERHUB_USERNAME`
- `DOCKERHUB_TOKEN`

The workflow logs in and adds `docker.io/<username>/edge-stack` tags alongside
GHCR. Without the secrets it publishes GHCR only.

Use a published image without building:

```bash
EDGE_IMAGE=ghcr.io/OWNER/edge-stack:latest sudo --preserve-env=EDGE_IMAGE ./deploy.sh --no-build
```

or set `EDGE_IMAGE` in `.env`.

## Troubleshooting

**ACME certificate not issued**

- Confirm the A record points at the server.
- Confirm inbound TCP 80 reaches Caddy or Nginx.
- If Nginx owns 80, check that the ACME location proxies to
  `127.0.0.1:8080` and `nginx -t` passes.
- Try `--staging` while debugging to avoid production rate limits.
- `docker compose logs --tail=100 edge-stack`

**Port already in use**

`deploy.sh` prints the owning process. Stop the old service or pin a different
port explicitly. Rerunning deploy stops only the `edge-stack` container before
probing.

**Container is unhealthy**

```bash
docker compose ps
docker compose logs --tail=100 edge-stack
docker inspect --format '{{json .State.Health}}' edge-stack
```

In domain mode the healthcheck waits for Caddy to obtain a certificate; a
pending ACME challenge can keep it unhealthy temporarily.

**Panel password lost**

```bash
docker compose exec edge-stack edge credentials
```

**Nginx conflict**

Deploy refuses to rewrite an existing `server_name` block. Add the include line
from the warning, or use `--nginx-force` for a dedicated panel domain.

## License

MIT. See [LICENSE](LICENSE).
