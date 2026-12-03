# EdgeStack 2.3：域名后台、可改后缀与出口诊断

## 更新后从哪里进后台？

- **已有域名 HTTPS 后台在 TCP 443**：打开 `https://你的域名/mytw`，无需输入端口，结尾 `/` 可省略。
- **私有后台（新装默认）**：仍只监听回环，不因为安装新版、设置域名或修改后缀而对外开放。照旧建立 SSH 隧道，打开 `http://127.0.0.1:2087/mytw`；自选过本地端口的仍用原端口。
- **旧后台在非标准端口**：普通升级保留端口和访问模式，把原网址末尾的 `/manage/` 换成 `/mytw` 即可。入口还没修改时，旧的 `/manage/` 书签会跳到默认路径；旧的子页面请从新入口打开。旧 `legacy` Basic Auth 不使用这个管理页，也不被自动迁移。

登录后的 **设置 → 管理后台后缀** 可修改网址最后一段，例如 `my-office`。继续使用当前账号和会话，不需要重启，不改域名、节点、端口、证书、订阅或用户密码。保存后会打开新网址，旧路径返回 404。若忘记，VPS 上运行 `sudo docker exec edge-stack edge info`（原生 `sudo edge-stack info`）即可查询，无需重置账号。**后缀不是密码。**

## VPS 上升级：按原安装方式选一条

升级期间代理会短暂断开。用不依赖这个节点的 SSH 或云控制台操作。以下只升级，不新增内核、地址或端口；只有确实需要新增核心时才加 `--enable-protocols LIST`。Docker Hub 不便时，以下的 `holliscc/edge-stack:2.3.0` 可统一换成 `ghcr.io/cyprecc/edge-stack:2.3.0`。以 root 登录时可省略 `sudo`。

### Docker 一键安装

```bash
image=holliscc/edge-stack:2.3.0
sudo docker pull "$image" &&
  sudo docker run --rm --network none --entrypoint /bin/cat "$image" /usr/local/bin/edge-install > edge-docker-upgrade.sh &&
  sudo bash ./edge-docker-upgrade.sh --image "$image" --upgrade &&
  sudo docker exec edge-stack edge info
```

容器名不是 `edge-stack` 时，给安装器加 `--name 原容器名`，并把 `docker exec` 的容器名一起替换。安装器保留旧容器和升级前的私有状态归档，并打印两者名称与路径。

### 原生免 Docker

```bash
base=https://github.com/cyprecc/docker-edge-stack/releases/download/v2.3.0
curl -fsSLO "$base/edge-stack-install.sh" &&
  curl -fsSLO "$base/edge-stack-install.sh.sha256" &&
  sha256sum -c edge-stack-install.sh.sha256 &&
  sudo bash ./edge-stack-install.sh --upgrade &&
  sudo edge-stack info
```

支持 Debian/Ubuntu、Alpine 3.22+（OpenRC）、Oracle Linux 9+（systemd），按所启用的核心下载校验过的 amd64/arm64 程序。安装器会打印包含旧程序、服务定义、CLI、原环境文件与状态归档的备份目录。

### Docker Compose

在**原部署目录**执行；不要对 Compose 的数据目录运行 Docker 一键安装器。升级前确保自己修改过的代码和配置已有备份，下面的 Git 命令要求仓库能快进。通常 `.env` 本来有具体的 `EDGE_PROTOCOLS`。如果从 2.1.x 升级且写的是 `all`，先将其改成现场原来使用的具体列表，避免新版 `all` 额外启用 sing-box。

```bash
sudo ./scripts/backup.sh &&
  git fetch origin --tags &&
  git merge --ff-only v2.3.0 &&
  sudo ./deploy.sh --non-interactive --no-build --image holliscc/edge-stack:2.3.0 &&
  sudo docker compose exec -T edge-stack edge info
```

所有方式都应在升级后运行 `edge doctor`（容器内）或 `sudo edge-stack doctor`（原生），再用原客户端确认已有节点可用。需要回退时，先停止新版，恢复**配套的旧程序/镜像、环境文件和升级前的数据**；不要删除原有状态后重新认领后台。备份含节点凭据与账号资料，请限制访问。

## 要把已有域名后台改成免填端口

**HTTPS 省略端口时，浏览器固定连 TCP 443。改后缀不会让 2087 或 17890 变成 443。**

- 新部署显式开启**有域名的直连 HTTPS 后台**时，默认用 TCP 443。推荐启用来源限制，例如 `--domain edge.example.com --panel-allow 192.0.2.25/32`（替换域名及你的管理公网 IP；Compose 另传 `--panel-access direct`）。若也启用新 VLESS，其默认 TCP 端口是 2443；已有 VLESS 的端口不会被移动。云端防火墙需允许证书签发所需的公网 TCP 80，管理 TCP 443 只放行管理来源，并按需放行节点端口。直接输入 `https://` 可避免浏览器先走 HTTP。
- **已有直连 HTTPS 后台**且 TCP 443 空闲：原安装器的升级命令可在 `--upgrade` 后加 `--panel-port 443`；Compose 可在新版 `deploy.sh` 的命令中加 `--panel-port 443`。预检会拒绝冲突，保留既有节点；由你确认域名解析、TCP 80 签证书与 TCP 443 可达。切换后用 `edge info` 查看新地址，再关掉旧管理端口的放行。
- **TCP 443 已由同一 IP 上的 VLESS REALITY 等节点占用**：两个独立 TCP 服务不能同时监听同一个地址的 443。可保留原后台端口/SSH，或在另一地址/已有的 HTTPS 网关上提供管理入口；不能只改 DNS 或后缀解决。此版本不会改节点端口，不自动配置 443 复用、改防火墙或接管已有前置。已经由 Nginx/其他网关提供 HTTPS 的环境，请在网关保留自己的证书和来源 ACL，并原样转发 console 路径和表单。不要把私有口无保护地转发到公网；和现有网站共用域名时还要限定管理路径（改后缀前同步网关规则）。

没有域名时，**仅在可信网络**可用来源受限的 HTTP 直连，把后台显式设为 `--panel-port 80` 后可打开 `http://服务器IP/mytw`。已有 `direct` 后台可通过升级命令改到 80；不能靠改端口把私有后台变成公开。HTTP 不加密，不建议在不可信网络输入密码；优先用域名 HTTPS 或 SSH 隧道。

## 本版也包含

- [`edge doctor` 与选配 IPv4 源地址绑定](network-diagnostics.zh-CN.md)。默认只读查进程、监听归属与证书；手动区分 VPS 自身的出口、经指定设备的真实转发出口；不增加公网 SOCKS5。外部回显不参与自动健康检查。
- Trojan、VLESS/WS、VMess/WS 的带证书校验 sing-box JSON，以及 VLESS REALITY Xray JSON。自签证书不靠关掉校验解决；XHTTP 仍使用适用的 Xray/Mihomo 配置。
