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

- **Panel access** uses HTTP Basic Auth. Domain mode puts it behind Caddy with a
  publicly trusted certificate. IP mode is HTTP only; use an SSH tunnel or put
  a TLS reverse proxy in front of it if the network is untrusted.
- **Subscription URLs** contain a random token. Anyone with the token can read
  the node credentials. Treat the token like a password.
- **REALITY** is camouflage, not a vulnerability fix. The configured SNI and
  destination must be reachable and consistent.
- **Hysteria2** uses a generated self-signed certificate; clients set
  `insecure=1`. The QUIC password and obfuscation password are the real access
  controls.
- **Container** runs as root inside the container because it binds privileged
  ports and manages `/data`. Compose drops all capabilities except
  `NET_BIND_SERVICE` and sets `no-new-privileges`.
- **Host hardening** is optional and idempotent. deploy.sh enables it by default;
  `--no-hardening` skips sysctl/swap/fail2ban/SSH changes but still opens the
  configured firewall ports. It never disables SSH password login unless
  `/root/.ssh/authorized_keys` already contains a usable key and
  `EDGE_SSH_DISABLE_PASSWORD=1` is explicitly set.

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
