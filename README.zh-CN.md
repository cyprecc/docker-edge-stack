# EdgeStack

一个容器，三种代理，一块私有面板。

EdgeStack 把 **Xray VLESS REALITY**、**Shadowsocks 2022**、**Hysteria2** 和
**Caddy** 打包进一个使用 host 网络的容器。主机侧的 `deploy.sh` 负责不适合放进
容器的事情：端口检测、可选的 BBR/sysctl/swap/防火墙/fail2ban/SSH 加固，以及
宿主机 Nginx 已经占用 80 端口时的 ACME 转发。

项目面向全新 VPS，也兼容已有 Nginx 的主机。仓库中不包含任何真实 IP、域名或
凭据。

> English documentation: [README.md](README.md)

## 特性

- **一条命令部署**：有域名时自动 HTTPS；无域名时使用 IP + HTTP 面板。
- **VLESS REALITY**（TCP）、**SS2022**（TCP+UDP）、**Hysteria2**（UDP）。
- 面板提供分享链接、二维码、Base64 订阅、Clash Meta YAML、圈 X 原生节点行。
- **Caddy** 通过 ACME HTTP-01 自动签发和续期面板证书。
- **兼容宿主机 Nginx**：Nginx 占用 80 时，脚本创建 ACME 转发片段，Caddy 的
  HTTP 监听改到 8080（不对外开放，由 Nginx 转发到 127.0.0.1:8080），证书仍由
  Caddy 管理。
- **幂等主机加固**：BBR/fq、sysctl、可选 swap、UFW 或 firewalld、fail2ban、
  SSH 限制、journald 限额。除非已有可用公钥且明确开启，否则不会关闭 SSH
  密码登录。
- amd64 / arm64 多架构镜像；构建时校验上游二进制 SHA-256。
- `./data` 持久化；密钥只生成一次并复用。
- 自带健康检查、备份、恢复、升级、卸载脚本。
- GitHub Actions 自动跑 CI 并发布 GHCR；可选 Docker Hub。

## 架构

```text
主机 :443/tcp  ── Xray VLESS REALITY ─┐
主机 :443/udp  ── Hysteria2            │
主机 :9443/*   ── Shadowsocks 2022     ├─ EdgeStack 容器（network_mode: host）
主机 :8443/tcp ── Caddy 面板（TLS）    │   /data：密钥、证书、面板、链接
主机 :80/tcp   ── Caddy ACME HTTP-01   ┘
                     │
                     └─ 如果 Nginx 占用 :80：
                        Nginx :80 → 127.0.0.1:8080（/.well-known/acme-challenge/）
```

容器内由 supervisord 管理 Xray、`ssserver`、Hysteria2 和 Caddy。因为直接使用
host 网络，`.env` 里的端口就是主机实际监听端口。

## 端口

| 用途 | 域名模式默认 | IP 模式默认 | 协议 |
| --- | --- | --- | --- |
| 面板 | `8443` | `2087` | TCP |
| VLESS REALITY | `443` | `443` | TCP |
| Shadowsocks 2022 | `9443` | `8443` | TCP + UDP |
| Hysteria2 | `443` | `443` | UDP |
| Caddy ACME | `80`（Nginx 后为 `8080`） | 无 | TCP |

域名模式面板地址是 `https://域名:8443/`；IP 模式是 `http://IP:2087/`。
所有端口都可配置。默认端口被占用时，脚本会为“未显式指定”的端口自动选择空闲
端口；如果是你手动指定的端口冲突，则直接报错并显示占用进程。

## 环境要求

- 有 root 权限的 Linux VPS（主要测试 Debian/Ubuntu；完整加固路径假设 systemd）。
- Docker Engine 24+ 与 Docker Compose v2；可用 `--install-docker` 安装。
- 公网 IPv4（纯 IPv6 主机需要手动调整）。
- 域名模式：域名 A 记录指向服务器。默认端口下放行 TCP 80（ACME）、TCP 8443
  （面板）、TCP 443（VLESS）、TCP+UDP 9443（SS2022）、UDP 443（Hysteria2）。
  deploy.sh 会把实际配置的端口写入 UFW/firewalld。Nginx 占用 80 时见下文。
- IP 模式：默认端口下放行 TCP 2087、TCP 443、TCP+UDP 8443、UDP 443；面板是
  HTTP，建议只通过 SSH 隧道管理。

## 快速开始

```bash
git clone https://github.com/cyprecc/docker-edge-stack.git
cd docker-edge-stack
sudo ./deploy.sh
```

交互流程会询问：

1. 域名（留空 = IP 模式）；
2. ACME 邮箱（域名模式）；
3. 确认公网 IP；
4. 面板与节点端口；
5. 面板密码（留空自动生成）；
6. 是否执行主机加固。

结束时输出面板地址、账号密码和三条节点链接。`.env`（权限 0600）和 `data/`
目录包含真实凭据。

### 域名模式

```bash
sudo ./deploy.sh \
  --domain edge.example.com \
  --email admin@example.com
```

执行前先把 `edge.example.com` 的 A 记录指向服务器。Caddy 通过 80 端口完成
HTTP-01 验证并签发 Let's Encrypt 证书，证书保存在
`data/caddy/storage/`，之后自动续期。

### IP 模式

```bash
sudo ./deploy.sh --domain "" --panel-port 2087
```

面板是明文 HTTP。建议使用 SSH 隧道：

```bash
ssh -L 2087:127.0.0.1:2087 root@203.0.113.10
# 然后打开 http://127.0.0.1:2087/
```

### 宿主机 Nginx 已占用 80

```bash
sudo ./deploy.sh --domain edge.example.com --nginx auto
```

当 Nginx 占用 80 时，脚本会：

1. 让 Caddy 的 ACME HTTP 监听 `8080` 端口（不对外开放；Nginx 转发到
   `127.0.0.1:8080`，8080 被占用则自动换端口）；
2. 写入 `/etc/nginx/snippets/edge-stack-acme.conf`；
3. 如果没有任何已有 server 块使用该域名，创建
   `/etc/nginx/conf.d/00-edge-stack-acme.conf`；
4. 执行 `nginx -t`、重载 Nginx，然后启动容器。

如果该域名已经被别的 Nginx server 块使用，脚本不会静默接管，而是写好片段并
提示你在对应 `server { }` 中加入：

```nginx
include /etc/nginx/snippets/edge-stack-acme.conf;
```

然后重新运行。`--nginx-force` 会强制创建独立的 80 端口 server 块（适合该域名
专用于面板的情况）。

证书和续期始终由 Caddy 负责；Nginx 只转发 ACME 路径。面板本身由 Caddy 在
`https://域名:8443/` 提供服务。

## deploy.sh 做了什么

1. 校验域名、IP、端口范围、密码长度和 TCP/UDP 冲突。
2. 探测端口前先停止旧的 `edge-stack` 容器，保证可重复执行。
3. 检测 80 端口是否由 Nginx 占用，必要时配置转发。
4. 写入权限 0600 的 `.env`；缺失时生成 UUID、SS2022 密码、Hysteria2 密码和
   混淆密码、订阅 token、面板密码。
5. 除非 `--no-hardening`，执行主机加固。
6. 构建镜像并以 `network_mode: host` 启动容器。
7. 等待健康检查，输出面板与节点链接。

常用参数：

```text
--non-interactive  不交互，使用参数/.env/默认值
--reconfigure      以当前 .env 为默认值重新询问
--caddy-port PORT  Caddy ACME HTTP 端口（80，Nginx 后为 8080）
--no-hardening     只放行防火墙端口，跳过 sysctl/swap/fail2ban/SSH
--install-docker   Docker 缺失时安装
--image IMAGE      使用已发布镜像而不是本地构建
--no-build         不构建，拉取/使用 EDGE_IMAGE
--staging          使用 Let's Encrypt staging（调试）
--dry-run          只打印解析后的方案，不做修改
--help             查看完整参数
```

## 面板与客户端

面板每个协议一张卡片，提供复制按钮、二维码、订阅地址、Clash Meta YAML 和
圈 X 原生节点行。

| 客户端 | 导入方式 |
| --- | --- |
| Shadowrocket | 订阅 `.txt`，或单独扫节点二维码 |
| Clash Meta / Verge / Stash | `sub/<token>.yaml` |
| Quantumult X | 把 `sub/<token>.qx.txt` 原生行放进 `[server_local]` |

圈 X 版本要求：SS2022 1.5.1+，VLESS REALITY 1.5.5+，Hysteria2 1.9.0 beta+。
Hysteria2 使用自签证书，链接和 Clash YAML 已设置 `insecure=1` /
`skip-cert-verify: true`。

订阅 token 等同密码，不要转发。轮换时修改 `.env` 的 `EDGE_SUB_TOKEN`，重建
容器即可让旧订阅失效。

## 日常运维

```bash
docker compose ps
docker compose logs -f --tail=100 edge-stack
docker compose exec edge-stack edge status
docker compose exec edge-stack edge credentials
docker compose exec edge-stack edge links
docker compose exec edge-stack edge rebuild
docker compose exec edge-stack edge restart
```

`edge credentials` 会打印面板密码，注意终端回滚和 shell 历史。

### 轮换密钥

1. `sudo ./scripts/backup.sh`
2. 修改 `.env` 中对应值。若要重新生成节点密钥，先从 `data/secrets.json`
   删除对应键，再把 `.env` 中的值留空；REALITY 私钥和公钥必须成对。
3. `docker compose up -d --force-recreate`
4. 客户端重新导入订阅。

生成的值会持久化到 `/data/secrets.json` 和 `.env`，普通重启不会轮换。

## 主机加固

`scripts/harden.sh --enable`（由 deploy.sh 调用）管理：

- `/etc/sysctl.d/99-edge-stack.conf`：内核支持时启用 BBR/fq，并调整 TCP 缓冲、
  syncookies、重定向/源路由等。
- 没有活动 swap 时创建 `/swapfile` 并写入 fstab；`EDGE_SWAP_SIZE=0` 可关闭。
- UFW（或已启用的 firewalld）：默认拒绝入站，放行 SSH、面板、VLESS、SS2022
  TCP+UDP、Hysteria2 UDP；域名模式额外放行 80/443。
- fail2ban SSH jail（systemd backend）。
- SSH 限制（`MaxAuthTries`、keepalive、关闭 X11），不修改密码认证。
- journald 大小限制。

只有同时满足以下条件才关闭 SSH 密码登录：

- `/root/.ssh/authorized_keys` 存在可用公钥；
- `EDGE_SSH_DISABLE_PASSWORD=1`；
- `sshd -t` 校验通过。

脚本不会重置 UFW，不会删除已有规则，可重复执行。`--status` 查看状态；
`--revert` 删除托管文件和 EdgeStack swapfile，但保留软件包和防火墙规则。

## 备份、恢复、升级、卸载

```bash
sudo ./scripts/backup.sh
sudo ./scripts/restore.sh /root/edge-stack/backups/edge-stack-YYYYmmdd-HHMMSS.tar.gz
sudo ./scripts/upgrade.sh
sudo ./scripts/uninstall.sh
sudo ./scripts/uninstall.sh --purge --remove-nginx --remove-hardening
```

备份包含 `.env` 和 `data/`，其中有节点密码、面板密码、订阅和 Caddy 证书，
不包含日志。请保持 0600 权限，不要放到公网。

`uninstall.sh` 默认只删除容器，保留源码、备份和主机加固。`--purge` 会永久
删除 `.env` 和 `data/`。

## 安全说明

- 强烈建议使用域名模式；IP 模式的面板是 HTTP。
- 面板使用 Basic Auth；Caddy 额外添加 CSP、no-sniff、no-referrer、no-store。
- 容器内是 root，但 Compose 丢弃除 `NET_BIND_SERVICE` 外的所有 capability，
  并设置 `no-new-privileges`。
- `data/` 和 `.env` 包含真实凭据，绝不能提交。
- 默认 REALITY 伪装目标是 `www.quadranet.com:443`（非 CDN 的 TLS 1.3 +
  HTTP/2 站点）；上线前请验证可达性和一致性，或用 `--sni` / `--dest` 指定
  自己的目标。
- 这是单管理员栈，不是多租户面板。

安全问题报告方式和威胁模型见 [SECURITY.md](SECURITY.md)。

## 本地开发与测试

```bash
python3 -m py_compile docker/rootfs/usr/local/lib/edge-stack/edge.py
bash -n deploy.sh
for f in scripts/*.sh; do bash -n "$f"; done

docker build -t edge-stack:local .
docker run --rm --entrypoint python3 \
  -e EDGE_PUBLIC_IP=203.0.113.10 \
  -e EDGE_PANEL_PORT=12087 \
  -e EDGE_VLESS_PORT=2443 \
  -e EDGE_SS_PORT=28443 \
  -e EDGE_HY2_PORT=2443 \
  -e EDGE_PANEL_PASSWORD=test-password-1234 \
  edge-stack:local /usr/local/lib/edge-stack/edge.py bootstrap
```

CI 会做语法检查、ShellCheck（error 级别）、构建镜像，并用保留文档地址分别
渲染和校验 IP 模式、域名模式配置。

要在一台正在运行的生产机上试容器而不碰默认端口，可使用备用端口和 IP 模式：
面板 `12087`、VLESS `2443`、SS `28443`、HY2 `2443/udp`。

## 发布

本项目发布在 `https://github.com/cyprecc/docker-edge-stack`。

### GitHub + GHCR

`publish` workflow 在 `main` 和 `v*` tag 上构建 amd64/arm64，推送到
`ghcr.io/cyprecc/edge-stack`。

```bash
docker pull ghcr.io/cyprecc/edge-stack:latest
```

发布 tag：

```bash
git tag v1.0.0
git push origin v1.0.0
```

### Docker Hub

配置仓库 Secrets 后，同一个 workflow 会额外推送
`docker.io/holliscc/edge-stack`：

- `DOCKERHUB_USERNAME`
- `DOCKERHUB_TOKEN`

本仓库已经配置好这两项。

```bash
docker pull holliscc/edge-stack:latest
```

不构建、直接使用已发布镜像：

```bash
EDGE_IMAGE=ghcr.io/cyprecc/edge-stack:latest sudo --preserve-env=EDGE_IMAGE ./deploy.sh --no-build
```

也可以把 `EDGE_IMAGE` 写入 `.env`。

## 常见问题

**证书没有签发**

- 确认 A 记录已经指向服务器。
- 确认外网 TCP 80 能到达 Caddy 或 Nginx。
- Nginx 占用 80 时，确认 ACME location 转发到 `127.0.0.1:8080`，且
  `nginx -t` 通过。
- 调试时用 `--staging` 避免正式环境限流。
- `docker compose logs --tail=100 edge-stack`

**端口被占用**

脚本会显示占用进程。停掉旧服务，或显式指定其他端口。重复执行时只会先停止
`edge-stack` 容器再探测。

**容器 unhealthy**

```bash
docker compose ps
docker compose logs --tail=100 edge-stack
docker inspect --format '{{json .State.Health}}' edge-stack
```

域名模式下健康检查会等 Caddy 拿到证书；ACME 暂时未完成时会短时间 unhealthy。

**忘记面板密码**

```bash
docker compose exec edge-stack edge credentials
```

**Nginx 冲突**

脚本不会改写已有 `server_name` 块。按提示把 include 行加入对应 server 块，
或对该专用域名使用 `--nginx-force`。

## License

MIT，见 [LICENSE](LICENSE)。
