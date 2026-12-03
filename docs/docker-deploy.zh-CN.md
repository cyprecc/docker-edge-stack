# Docker 一键部署 EdgeStack

本页使用固定版本 `holliscc/edge-stack:2.3.0`（Linux amd64/arm64），同版镜像也通过 `ghcr.io/cyprecc/edge-stack:2.3.0` 分发。不要把本地 `dist/` 中的旧镜像当作新版。若只有 2.0.1 镜像，新装时请显式传 `--panel-access private`；该旧镜像不包含新版的出站限制。

## 新装

### 先备好 Docker Engine 和 Bash

- **Debian / Ubuntu**：用已有的本地 Docker Engine，未安装可按 [Docker 官方文档](https://docs.docker.com/engine/install/)安装。单文件安装不依赖 Compose。
- **Alpine 3.22+（OpenRC）**：先确认同版本的 `community` 仓库已启用。作为 root 运行：

```sh
apk add --no-cache bash docker
rc-update add docker default
rc-service docker start
```

- **Oracle Linux 9+（systemd）**：已有 Docker Engine 可直接跳过下面这段。否则在干净的 Oracle Linux 上，可使用 Docker 的 [RHEL RPM 源](https://docs.docker.com/engine/install/rhel/)和 Oracle 的 BaseOS/AppStream，作为 root 运行：

```bash
. /etc/os-release
major="${VERSION_ID%%.*}"
dnf -y --releasever="$major" install ca-certificates bash dnf-plugins-core container-selinux
dnf config-manager --add-repo https://download.docker.com/linux/rhel/docker-ce.repo
dnf -y --releasever="$major" install docker-ce docker-ce-cli containerd.io
systemctl enable --now docker
```

这里需要的是本机运行的 **Docker Engine**，不是 podman 的 `docker` 兼容命令。若已有 Podman 或其他业务依赖的运行时，先确认 DNF 的变更，不要为安装 EdgeStack 移除现有运行时；可改用免 Docker 版。

### 安装 EdgeStack

没装 Docker 的 1 核 1 GiB VPS 可选[免 Docker 部署](native-deploy.zh-CN.md)；已有 Docker 则优先用发布镜像，避免本机镜像构建。

在安装了 Docker Engine 的 Linux VPS 上执行（无需 Git、Python 或 Compose；建议使用当前 Docker Engine/CLI）。安装器通过本机 Docker daemon 启动服务，不自动改 SSH、防火墙、Nginx 或 DNS。

```bash
sudo docker run --rm --network none --entrypoint cat holliscc/edge-stack:2.3.0 /usr/local/bin/edge-install > edge-docker-install.sh \
  && sudo bash ./edge-docker-install.sh --image holliscc/edge-stack:2.3.0
```

访问 Docker Hub 不便时，可把命令中的**两处**镜像地址都换成 `ghcr.io/cyprecc/edge-stack:2.3.0`。

新装自动探测公网 IPv4，默认只开 VLESS，后台为 **回环 HTTP 2087**，不开放公网订阅。命令里的 `sudo` 在已登录 root 的机器上可省略（Alpine 精简版通常没有 `sudo`）。Oracle 云 NAT 上若无法识别公网 IPv4，请直接传 `--ip`。SELinux 主机使用 `:Z` 标记专用数据目录，无需关闭 SELinux；不要把其他业务目录共享为本容器数据。自动识别失败时在最后加 `--ip 公网IPv4`；要启用全部模板再加 `--protocols all`。容器使用 host 网络，不需要 `-p`，常驻容器不挂载 Docker socket。安装器不会覆盖同名容器。

1. 在 VPS 上用 `sudo docker exec edge-stack edge credentials` 领取一次性认领码，在网页自行设置账号密码。用 `sudo docker exec edge-stack edge info` 查看实际地址和端口（不含密码）。
2. 在**自己的电脑**运行下面的 SSH 命令，保持连接，然后打开 `http://127.0.0.1:2087/mytw`。
3. 在「入站」选择协议和端口，在「设备」添加独立凭据并导入。托管新入站添加有效设备后才监听，额外节点端口需自行放行。

```bash
ssh -N -L 127.0.0.1:2087:127.0.0.1:2087 USER@服务器IP
```

| 用途 | 新装端口及放行建议 |
| --- | --- |
| 管理后台 | `127.0.0.1:2087/tcp`，**不要对公网放行** |
| VLESS REALITY | `443/tcp`，默认启用 |
| Shadowsocks 2022 | IP 模式 `8443/tcp+udp`，域名模式 `9443/tcp+udp`；启用才需要 |
| Hysteria2 | `443/udp`；启用才需要 |
| ACME HTTP-01 | `80/tcp`，仅使用域名签发公网证书时需要 |

`--dir` 可更改数据目录（默认 `/opt/edge-stack/data`，传参为其父目录）；`--panel-port`、`--vless-port`、`--ss-port`、`--hy2-port` 可指定端口。如启用 SS 或 Hysteria2，新版会拒绝客户端连到回环、私网及链路本地等目标；原来依赖代理访问内网的配置会受影响。

### 可选：域名和公网管理

把域名的 A 记录指向 VPS，在安装时传 `--domain edge.example.com`，或在管理页的「域名」中预览和确认绑定。**私有模式下，绑定域名只改变节点广告地址，不发布后台；仍然从原 SSH 隧道管理。** 更换节点地址后重新导入客户端配置。

确实不能使用 SSH 隧道时，推荐同时传 `--domain edge.example.com --panel-allow 192.0.2.25/32`（换成你自己的域名及管理来源地址）。域名 HTTPS 后台默认用 TCP 443，网址是 `https://edge.example.com/mytw`；若不加来源限制而显式选 `--panel-access public`，请在云安全组只允许运维来源。TCP 80 用于签发、续期；仅用 IP 且显式选 public 时仍用原默认 `17890/tcp` 与自签证书，不要忽略证书告警再输入密码。[已有监听冲突的处理](upgrade-2.3.zh-CN.md#要把已有域名后台改成免填端口)。`--panel-access legacy` 只用于兼容已有部署：旧 IP 模式是明文 HTTP。若只需要客户端自动更新、不需要公网管理，请用[源码部署的独立 HTTPS 订阅](../README.zh-CN.md#域名直连)。

### 证书、备份和升级

更新、按需增加内核和回退见 [升级到 2.3](upgrade-2.3.zh-CN.md#vps-上升级按原安装方式选一条)。可信来源 HTTP 直连和 `--firewall` 见 [2.1 文档](upgrade-2.1.zh-CN.md)。

- 托管 Trojan TLS 和 VLESS/VMess TLS/WS 默认提供固定证书的 Mihomo/Xray 配置。若要使用通用链接，把与节点地址匹配、客户端信任的证书全链和未加密私钥放在数据目录的 `tls/fullchain.pem` 和 `tls/privkey.pem`，私钥权限 `0600`。续期由证书管理工具负责，更新后重启并按需重新导入。旧 Hysteria2 证书不受此设置控制。
- **Docker 安装器部署**：按照 [2.3 的 `--upgrade` 命令](upgrade-2.3.zh-CN.md#docker-一键安装) 更新，不使用新装命令。升级保留现有访问模式、端口和节点凭据，备份原数据并保留旧容器；回退先停新版，再恢复与旧容器配套的数据。已有公开后台不会被自动收口。
- **已有 Compose 或公开订阅**：不要对其数据目录运行这个 Docker 安装器。请在原部署目录按 [README 的迁移步骤](../README.zh-CN.md#已有部署迁移)先备份，再预览和升级。
- 备份含数据库、证书和全部节点凭据，须限制读取；恢复旧备份后重新核查设备撤销记录。排障用 `sudo docker exec edge-stack edge status` 或 `sudo docker logs --tail 60 edge-stack`，不要公开凭据。

### 本地包与发布（维护者）

离线安装需先校验目标架构的 tar（`x86_64` 对应 amd64，`aarch64` 对应 arm64）及可信发布方提供的 SHA-256，再 `sudo docker load -i 文件名.tar`。用导入的实际标签提取安装器；若是自建标签，最后传 `--image 同一标签`，避免安装器拉取别的版本。不要把旧 tar 重打标签当作新版。

确认目标命名空间和发布权限后，可在开发机源码目录手动发布：

```bash
docker login -u holliscc
docker buildx build --platform linux/amd64,linux/arm64 --tag holliscc/edge-stack:2.3.0 --push .
docker buildx imagetools inspect holliscc/edge-stack:2.3.0
```

或使用现有 GitHub Actions 工作流发布新的版本标签。不要把登录令牌、`.env`、`data/` 或部署私钥加入镜像或提交 Git。
