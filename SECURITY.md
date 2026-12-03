# Security policy

## Reporting

Please report security issues privately to the repository maintainer, not in a
public issue. Include the version, a minimal reproduction, and the impact.

Do not paste any of the following into an issue, pull request, chat, or log:

- `.env`, `/data/secrets.json`, or `/data/runtime.json`
- REALITY private keys, UUIDs, SS2022/Hysteria2 passwords, subscription tokens
- panel passwords or session cookies
- a real server IP address or domain unless it is already public

## Threat model

EdgeStack is a self-hosted proxy panel. It is designed for a single trusted
operator, not as a multi-tenant control plane.

- **Panel access** defaults to loopback for new installations. A one-time code
  claims the account; subsequent browser sessions expire after seven days and
  are revocable. Passwords are salted and hashed. Use an SSH tunnel or HTTPS.
  Plain HTTP by IP requires an explicit source allowlist; the allowlist does
  not protect against interception on an untrusted network. Legacy Basic Auth
  exists only to preserve previous deployments.
  The Docker installer's explicit `--panel-access public` publishes the HTTPS
  console: restrict the source addresses in your cloud firewall and verify the
  certificate before sending credentials. With a DNS name, direct HTTPS defaults
  to TCP 443 on fresh installs; upgrading does not change the old access mode or
  listener. The editable console suffix (default `mytw`) is not an access control. Existing public/legacy panels are
  not migrated automatically; legacy IP mode is unencrypted HTTP. `/healthz`
  only answers loopback peers; never forward the panel through a public reverse
  proxy in private mode. The subscription listener never serves management.
- **Subscription URLs** contain a bearer token. Anyone with it can read the
  node credentials. New public subscriptions are opt-in and use a separate
  HTTPS listener which never serves the dashboard. Caddy access logs are off;
  legacy log files are not removed. If a token was exposed, rotate it. This does
  not revoke credentials already downloaded by clients.
- **REALITY** is camouflage, not a vulnerability fix. The configured SNI and
  destination must be reachable and consistent. Use an authorized target. If
  `EDGE_REALITY_DEST` is empty it follows `EDGE_SNI` on port 443; an explicitly
  configured backend is retained.
- **Client egress**: With host networking, a device credential must not double as
  access to the VPS's internal network. The pinned Xray Freedom outbound has a
  private/reserved-IP policy. SS (including AEAD) and Hysteria2 use native ACLs
  for original and managed listeners, including loopback, RFC 1918, shared,
  link-local and IPv6 ULA destinations. IP rules also apply to resolved names.
  This changes existing private-network use; it does not protect services on
  globally routed addresses or replace the host/cloud firewall. Use the cloud
  provider's metadata protections as well. Hysteria uses a local 404 unless
  `EDGE_MASQUERADE_URL` explicitly selects an operator-controlled upstream.
- **Diagnostics and egress binding**: `edge doctor` is local-only by default. With explicit egress tests it contacts fixed HTTPS IP-echo services, using a short-lived authenticated loopback client for node tests. Do not confuse a local result with remote reachability. Optional `EDGE_EGRESS_IPV4` binds client forwarding to an existing address and rejects IPv6 forwarding; it does not install firewall, routing or NAT rules. It does not provide an upstream SOCKS5 service or change panel access.
- **Managed TCP TLS templates** use a certificate pin in native exports when running with a generated certificate. Only a certificate installed by the operator enables generic share links. Keep private keys out of the Docker build context and client exports.
- **Hysteria2** uses a generated self-signed certificate. New managed exports pin
  its SHA-256 digest; use a client that enforces the pin (official Hysteria
  config or Mihomo provider). Original exports still skip validation for
  compatibility. Re-export managed profiles if the certificate is replaced.
- **Container** runs as root inside the container because it binds privileged
  ports and manages `/data`. Compose drops all capabilities except
  `NET_BIND_SERVICE` and sets `no-new-privileges`. A dedicated bind mount is relabeled
  with `:Z` on SELinux systems; do not reuse a shared application or system directory.
- **Native deployment** runs under the dedicated `edgestack` account with only
  `CAP_NET_BIND_SERVICE` effective, on systemd or Alpine OpenRC. Its settings and credentials stay in `/etc/edge-stack`
  and `/var/lib/edge-stack`; it defaults to the same loopback panel and ACLs.
- **Host changes** are opt-in. `--firewall` can install a root-owned host helper
  for active UFW or firewalld. It verifies that the requested high TCP/UDP ports
  have listeners owned by the deployment and never opens the management port.
  Review the settings before enabling it. `--hardening` is separate.
  SSH password authentication is only changed when hardening is requested,
  `EDGE_SSH_DISABLE_PASSWORD=1` is set, the root authorized-keys file has a
  non-comment entry and the generated sshd configuration passes validation.
  Test key-based login before setting it.
- **Trust local files.** Keep `.env` and `data/` private. Shell deployment tools
  source local `.env`; never source or restore untrusted ones. Existing backup
  scripts create private but unencrypted archives.

## Secret rotation

1. Stop the stack or take a backup.
2. Change the relevant value in `.env`. To regenerate a node secret, remove its
   key from `data/secrets.json` and set the `.env` value to empty.
3. Recreate the container: `docker compose up -d --force-recreate`.
4. Re-import subscriptions on clients.

Rotating the REALITY keypair requires both `EDGE_REALITY_PRIVATE` and a matching
`EDGE_REALITY_PUBLIC`. The bootstrap process verifies the pair and refuses to
start on a mismatch.

## Supported versions

Security fixes target the current `main` branch and the latest tagged release.
The pinned upstream versions are listed in `Dockerfile` and `README.md`.
