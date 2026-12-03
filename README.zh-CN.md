# EdgeStack

面向 Linux VPS 的单机代理栈：一个 Compose 部署管理 **VLESS REALITY、Shadowsocks 2022、Hysteria2**，提供私有页面、节点链接、二维码与客户端配置。

- [English documentation](README.md)
- [Docker Hub 发布和 VPS 一键安装](docs/docker-deploy.zh-CN.md)
- [1 核 1 GiB：免 Docker 安装](docs/native-deploy.zh-CN.md)
- [2.3 域名免端口、可改后台后缀和升级命令](docs/upgrade-2.3.zh-CN.md)
- [2.2 手机后台与完整协议目录](docs/upgrade-2.2.zh-CN.md)
- [EdgeStack 2.0 完整方案：后台页面、部署、协议、导入与验收](docs/edgestack-2.0.zh-CN.md)

**同一个私有后台支持 10 个入站模板**：VLESS REALITY、Trojan TLS、VLESS TLS/WS、VMess TLS/WS、VLESS TLS/XHTTP、Shadowsocks 2022、Shadowsocks AEAD、Hysteria2、AnyTLS 和 TUIC v5。已具备入站启停、端口预检、独立设备凭据、按协议导入、撤销和回滚。旧节点和订阅保留。分设备 HTTPS 订阅、流量/配额和多服务器管理尚未接入。

## 一键部署

**小机器且尚未装 Docker**：Debian / Ubuntu、Alpine 3.22+（OpenRC）、Oracle Linux 9+（systemd）可用 [GitHub 一键安装](docs/native-deploy.zh-CN.md#github-一键新装)，不需要 Git、Node.js 或 Docker；也可从源码运行 `sudo ./install-native.sh --ip 203.0.113.10`（换成你的公网 IP）。默认只开 VLESS 与私有后台。已有 Docker 则先用预构建镜像，不必为省内存迁移。

**仅用 Docker**：用 [Docker 一键部署说明](docs/docker-deploy.zh-CN.md)。2.0.1 安装器可能默认公开后台；新装请显式传 `--panel-access private`。Alpine 或 Oracle Linux 上的 Docker 部署建议使用 2.0.3 或更新镜像。

**已有 Compose 或需要 Nginx / HTTPS 订阅**：仍用下面的源码部署方式。

准备 Linux、Docker Engine 24+ 与 Compose、Python 3.9+ 和 iproute2（Alpine 须安装 `iproute2-ss`）。命令在 VPS 的可信本地工作目录执行，Docker 也要连接该 VPS 的本地 daemon。云主机 NAT 无法自动识别公网 IPv4 时，显式提供 `--ip`；该地址用于节点导出，不是强制绑定到本机网卡。

```bash
git clone https://github.com/cyprecc/docker-edge-stack.git
cd docker-edge-stack
sudo ./deploy.sh
```

部署向导可选 IP/域名、启用协议和监听端口；新管理员在网页设置账号密码。**新装默认只启用 VLESS，后台只监听 `127.0.0.1:2087`，不开放公网订阅。** 不自动改防火墙、SSH、sysctl 或 swap。Docker 安装需显式指定 `--install-docker`（支持的发行版包）。

### IP 直连

```bash
sudo ./deploy.sh --non-interactive --ip 203.0.113.10 --protocols vless
```

替换示例 IP。没有域名不需要证书签发流程；按需在云安全组/防火墙放行节点使用的端口，不要开放后台端口。

### 域名直连

将 `edge.example.com` 的 A 记录指向 VPS。若发布 AAAA，确保证书验证和所选节点监听确实可通过 IPv6 到达；本部署器以 IPv4 为主。域名只改变节点广告地址，**不因填写域名就开放 HTTPS 面板或订阅**。

```bash
sudo ./deploy.sh --non-interactive --domain edge.example.com
```

若需要手机等客户端自动更新订阅，显式提供独立的 **HTTPS 订阅端口**：

```bash
sudo ./deploy.sh --non-interactive --domain edge.example.com \
  --subscription-port 8443 --email admin@example.com --protocols vless,ss2022
```

额外允许公网 TCP 8443（订阅）和 TCP 80（ACME HTTP-01）。公开端口只返回有效令牌对应的订阅；其他路径不提供管理页、健康接口或目录列表。Caddy 管理证书和续期。令牌是凭据，不要分享。不同协议/站点不能抢同一 TCP 端口；TCP/UDP 同号可以共存。

### 管理面板与导入

在自己的电脑建立 SSH 隧道（替换 SSH 用户和地址）。使用私有面板时，访问 `http://127.0.0.1:2087/mytw`；根路径仍展示原有节点和订阅。两处共用七天浏览器会话；新装需领取一次性认领码，已有部署保留原账号。HTTP 默认仅在 SSH 隧道内；登录后在「设置 → 管理后台后缀」修改，保存即生效。若要用 `https://你的域名/mytw` 免填端口，需显式启用 HTTPS 后台并使用 TCP 443；[看配置和端口冲突说明](docs/upgrade-2.3.zh-CN.md#要把已有域名后台改成免填端口)。

```bash
ssh -N -L 127.0.0.1:2087:127.0.0.1:2087 USER@203.0.113.10
# 在 VPS 上单独领取认领码：
sudo docker compose exec edge-stack edge credentials
```

看不到某个模板时，在「入站 → 全部 10 种协议」看需要启用的内核。已安装的 Docker 或原生部署请用 [2.3 升级命令](docs/upgrade-2.3.zh-CN.md#vps-上升级按原安装方式选一条)。Compose 新装需要全部协议时：

```bash
sudo ./deploy.sh --non-interactive --panel-access private --protocols all
```

在「入站 → 新建节点」可以接受推荐或手改，保留首台设备便可直接导入。新入站添加首个设备后才监听，最后一个有效设备撤销后停止监听。显式启用 `--firewall` 时独立宿主助手同步符合条件的托管端口；云安全组仍需手动放行。VLESS 也可以用默认入站，不用多开端口。

| 托管协议 | 导入方式与要求 |
| --- | --- |
| VLESS REALITY | 链接、二维码、Base64 文本、Mihomo Provider YAML。当前 Xray 版本要求 REALITY 客户端支持混合密钥交换；以当前 Xray 或已实测的 Mihomo 版本为准。 |
| Shadowsocks 2022 | 链接、二维码、Mihomo Provider YAML、shadowsocks-rust 客户端 JSON；客户端需支持 SS2022 多用户双密钥。 |
| Hysteria2 | 优先用官方客户端配置（证书和配置放在同一目录）或 Mihomo Provider YAML，两者都校验证书 SHA-256 固定值。链接和二维码仅用于确认支持固定值的客户端。若证书更换，重新导入。 |
| Trojan TLS、VLESS TLS/WS、VMess TLS/WS、VLESS TLS/XHTTP | 随 `vless` 启用。默认导出带证书固定值的 Mihomo Provider 或 Xray JSON；XHTTP 使用 HTTP/2 `stream-up`。受信证书可启用链接和二维码。 |
| AnyTLS、TUIC v5 | 随 `singbox` 启用；添加有效设备后才启动共享进程。自签证书用 sing-box 1.13+ JSON 或支持对应协议的 Mihomo Provider。 |
| Shadowsocks AEAD | 随 `ss2022` 启用。面向旧客户端的 `chacha20-ietf-poly1305` 模板；每个监听端口只能有一个有效设备，需同端口多设备请选择 SS2022。 |

应用时只变更受影响的代理进程：VLESS 或 SS2022 的同协议连接可能短暂重连；Hysteria2 只重启所改的托管入站。**其他设备不需要换配置。**「版本」回滚不会恢复已撤销凭据，托管设备也不会自动加入原有公开订阅。

**原有导出页（`/`）：**

| 客户端 | 导入 |
| --- | --- |
| Shadowrocket、v2rayN / v2rayNG 等 | 使用当前版本支持的节点链接、二维码或 Base64 订阅 |
| Clash Meta / Verge / Mihomo | 下载并导入 YAML；这是完整配置，不要直接替换仍需使用的自定义规则 |
| Quantumult X | 下载原生节点行，加入 `[server_local]`；确认版本支持对应协议 |

默认可扫码、复制单节点或下载文件；没有公网订阅时不要将管理机的回环链接分享给手机。已关闭的协议不会进入导出。旧 Hysteria2 导出保持兼容（跳过证书校验）。新设备请在托管后台创建并使用带证书固定值的配置。更细粒度的客户端验证和筛选见 2.0 方案。

### 预检、端口与 Nginx

```bash
sudo ./deploy.sh --dry-run --non-interactive --domain edge.example.com \
  --subscription-port 8443 --protocols all
```

`--dry-run` 只显示计划，不安装、写文件、停止服务或输出密码。默认端口遇到冲突可自动选择；显式指定的冲突端口直接报错。已有容器在预检和镜像构建期间保持运行。

| 用途 | 默认 | 监听 |
| --- | --- | --- |
| 管理面板 | 2087 | TCP，仅回环 |
| VLESS | 443 | TCP，启用时公开 |
| SS2022 | IP 8443 / 域名 9443 | TCP + UDP，启用时公开 |
| Hysteria2 | 443 | UDP，启用时公开 |
| 独立 HTTPS 订阅 | 关闭 | 显式指定 TCP 端口 |
| ACME HTTP-01 | 80 | 仅需要公网 TLS 时启用 |

公网 TCP 80 已由宿主机 Nginx 占用时，`--nginx auto` 只配置 ACME 路径转发到 Caddy 回环端口（默认 8080）。没有同名站点时可生成独立的 :80 块；如果已有站点，按提示将 `include /etc/nginx/snippets/edge-stack-acme.conf;` 加进对应的 HTTP server 块后重跑。不改写现有 server 块，Nginx 校验/重载失败时恢复本次写入的文件。云安全组不用开放回环后端端口。

`--firewall` 只作用于**已运行**的 UFW 或 firewalld，可安装托管节点端口助手，不启用防火墙、不重置策略、不开放私有面板。`--hardening` 独立启用原有 BBR/sysctl、swap（`EDGE_SWAP_SIZE=0` 禁用）、fail2ban、SSH 和 journald 调整；有业务的 VPS 先检查这些改动。完整参数见 `./deploy.sh --help`。

## 已有部署迁移

先运行 `sudo ./scripts/backup.sh` 和 `sudo ./deploy.sh --dry-run --non-interactive`。检测到旧运行数据时，默认保留原有公开面板模式、节点协议和端口；不替换持久化密钥。旧 IP 面板是明文，建议尽快显式迁移。

若旧域名面板在 TCP 8443，想**保留原订阅链接**但不再公开后台，可把旧端口赋给独立订阅：

```bash
sudo ./deploy.sh --non-interactive --panel-access private \
  --panel-port 2087 --subscription-port 8443
```

沿用 `.env` 内域名、节点端口与令牌。若只是从旧 IP 模式切到私有面板，不加 `--subscription-port`，之后重发导出或迁移到域名 HTTPS。新部署不会再写订阅访问日志；**不会删除你已有的历史访问日志**，如果旧日志已外泄，需轮换令牌；只换订阅令牌不会吊销已经导入的代理凭据。

## 运维

```bash
sudo docker compose ps
sudo docker compose logs -f --tail=100 edge-stack
sudo docker compose exec edge-stack edge status
sudo docker compose exec edge-stack edge doctor       # 默认只读，不访问公网
sudo docker compose exec edge-stack edge credentials   # 含一次性认领码时不要分享
sudo docker compose exec edge-stack edge links         # 包含节点凭据，按需执行
sudo docker compose exec edge-stack edge rebuild
sudo ./scripts/backup.sh
sudo ./scripts/upgrade.sh
```

旧节点密钥在 `data/secrets.json`，托管入站、设备凭据和版本在 `data/management.sqlite3`。备份时不要同时应用后台配置；当前备份是包含凭据的未加密归档，权限保持 0600。仅恢复可信备份：`sudo ./scripts/restore.sh /path/to/backup.tar.gz`。若恢复包含撤销前状态的旧备份，需重新检查和撤销相关设备。`scripts/uninstall.sh` 默认保留数据；`--purge` 永久删除 `.env`/`data`。

已有 GitHub/GHCR 和 Docker Hub 发布工作流支持 amd64/arm64。若用 `--no-build --image IMAGE`，镜像必须支持面板隔离和后台（镜像标签 `io.edgestack.panel-access=1`、`io.edgestack.manager=3`）；更早的发布镜像不适用于这份部署脚本。指定发布版可避免在 VPS 上构建镜像。

用 [转发、出口诊断与多 IP 配置](docs/network-diagnostics.zh-CN.md) 区分公布的入口、VPS 出口、经节点的出口。新版支持手动指定本机已分配的出站 IPv4；不用时不改系统默认路由。EdgeStack 不新增公网 SOCKS5 监听。

## 测试与边界

```bash
python3 -m unittest discover -s tests -v
# 安装相应版本的 Caddy 后，也可以本地验证 TLS、路由和回环隔离：
python3 tests/caddy_smoke.py
```

SS（含 AEAD）和 Hysteria2 对基础与托管入站都限制出站访问回环、内网、链路本地地址（含常见云元数据）；Xray 保留内核的私网阻断。以前用节点访问内网的设备会受影响。Hysteria2 未配置 `EDGE_MASQUERADE_URL` 时直接用本地 404，不再把陌生请求转给第三方。详见[依据与限制](docs/edgestack-2.0.zh-CN.md#4-安全与可用性)。

CI 构建镜像并启动容器做集成检查。端口隐藏不是协议不可识别；本机健康不等于客户端端到端连通，也不能证明大陆线路未受过滤。隐私及安全说明见 [SECURITY.md](SECURITY.md)。

MIT，见 [LICENSE](LICENSE)。
