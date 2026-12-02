# EdgeStack 2.1：首次登录、节点向导与升级

## 首次登录

新装默认只启用 VLESS，管理入口仍是 **`127.0.0.1:2087`**。建立 SSH 隧道并打开 `http://127.0.0.1:2087/manage/`：

```bash
ssh -N -L 127.0.0.1:2087:127.0.0.1:2087 USER@VPS_IP
```

在 VPS 上任选对应命令领取**一次性认领码**，然后在网页自行设置账号、密码（2.1.x 至少 12 个字符；[2.2 起取消最短长度限制](upgrade-2.2.zh-CN.md)）：

| 部署方式 | 在 VPS 上执行 |
| --- | --- |
| Docker 一键安装 | `sudo docker exec edge-stack edge credentials` |
| Docker Compose | `sudo docker compose exec edge-stack edge credentials` |
| 免 Docker | `sudo edge-stack credentials` |

同一浏览器和地址下，登录后可直接回到后台，最长 **7×24 小时**，不是每次访问都续期。退出会立即撤销本次会话。升级已有私有或 HTTPS 后台时，原账号密码保留，但需要重新登录一次。要重设管理员，用上表命令把 `credentials` 换成 `reset-login`，然后重新认领；旧会话全部失效，代理节点和设备不受影响。认领码、备份和客户端导出都不能公开。

### 没域名，使用 IP + HTTP

只有在**可信网络**（如管理 VPN、内网）使用，不能把明文管理开放给所有来源。`--panel-allow` 填**管理电脑的出口 IP 或网段**，不是 VPS IP；建议同时把云安全组的后台端口限制在同一来源。仅有来源限制不能防止链路窃听；互联网管理优先使用 SSH 隧道或绑定域名后用 HTTPS。

- Docker 一键安装或 Compose：在安装命令最后加 `--panel-access direct --panel-allow 198.51.100.25`。
- 免 Docker 新装：加 `--panel-allow 198.51.100.25`。
- 已装的 Compose 或免 Docker：在 `.env` 或 `/etc/edge-stack/edge.env` 写 `EDGE_PANEL_ACCESS=direct` 和 `EDGE_PANEL_ALLOW=198.51.100.25`，然后重建容器或 `sudo edge-stack restart`。示例 IP 要替换成实际管理来源。

直连默认后台入口是 `http://VPS_IP:2087/manage/`；域名配置生效后是 `https://你的域名:2087/manage/`，签发需要该域名的 DNS 和公网 TCP 80 可达。地址变更时需重新登录。

## 新增节点和宿主机防火墙

「入站 → 新建节点」会按已装内核、TCP/UDP 的实际占用、已保留端口和协议模板预填。保留首台设备名称后，预览、确认一次就会创建入站和设备，并直接进入导入页。端口、协议、名称和适用的 WS 路径可手改；证书、REALITY 目标等继承部署设置。推荐随 EdgeStack 版本维护，不扫描外部服务器，也不自动采用网上的目标地址、混淆或换端口策略；不是线路不被封的保证。

自动放行需要宿主机管理员**一次授权**：Docker 一键安装、Compose 部署器、免 Docker 安装或升级均可加 `--firewall`。Docker 宿主机另外需要 Python 3.9+ 和 `ss`（Alpine 的 `iproute2-ss`）。助手只同步**已实际监听的托管代理端口 1024–65535** 至已经运行的 UFW 或 firewalld（默认区域），不会启用防火墙、不打开管理端口、不改云安全组。停用节点或撤销最后一个设备后会收回助手自己的规则；不会删除已有的手工规则。低端口、基础节点、只用 nftables/iptables 的主机和云安全组仍由管理员配置。

如果已经装好、不想重跑安装，可以把 GitHub Release 的 `edge-firewall-install.sh` 与 `edge-firewall.py` 下载到同一个目录，再以 root 运行 `bash edge-firewall-install.sh /实际的/data`。Docker 一键安装默认是 `/opt/edge-stack/data`，Compose 是项目的 `data/`，免 Docker 是 `/var/lib/edge-stack`。一台主机配置一个助手。后台会显示助手状态；规则同步有数秒延迟。

## 升级到 2.1.1

先确认你原来用哪一种安装方式。这里是更新应用，不是重装节点。已登录 root 就去掉 `sudo`。

### Docker 一键安装的容器

```bash
sudo docker run --rm --network none --entrypoint cat holliscc/edge-stack:2.1.1 /usr/local/bin/edge-install > edge-docker-install.sh \
  && sudo bash ./edge-docker-install.sh --image holliscc/edge-stack:2.1.1 --upgrade
```

自定义容器名要加 `--name 原容器名`。更新保留环境参数、数据目录与端口；旧容器改名保留，停机数据备份在数据目录的上一级。想同时启用上述自动规则可在命令末尾加 `--firewall`。升级后若要回退，先停止并移除新容器，按安装输出恢复升级前的数据归档，再把旧容器改回原名并启动；不要让两个容器同时写同一个目录。

### 免 Docker

```bash
curl -fsSL https://github.com/cyprecc/docker-edge-stack/releases/download/v2.1.1/edge-stack-install.sh -o edge-stack-install.sh \
  && sudo bash ./edge-stack-install.sh --upgrade
```

可加 `--firewall`。原设置原样保留，更新前会将旧程序、服务文件、CLI 与状态归档到输出的 `/opt/edge-stack-backup.…`。出现启动问题时保留备份，停止新服务后再恢复旧程序、服务和数据，不能只把旧程序覆盖回去。Debian / Ubuntu / Oracle Linux 使用 systemd，Alpine 使用 OpenRC。

### Docker Compose

在原项目目录先备份，再快进到已发布的版本。勿覆盖自己的修改；若检出不是 `main` 或快进失败，先处理本地改动。示例使用支持 `--no-build` 的镜像，不在小机现场构建：

```bash
sudo ./scripts/backup.sh
git fetch origin main --tags
git merge --ff-only v2.1.1
sudo ./deploy.sh --non-interactive --no-build --image holliscc/edge-stack:2.1.1
```

如果原来是 `legacy` 公共后台，可加 `--panel-access private --panel-port 2087` 切换到 2.1 管理页；需要保留旧域名 HTTPS 订阅地址时，另传 `--subscription-port 原订阅端口`。升级后自查 `/manage/` 和现有客户端能否连接，再清理备份。
