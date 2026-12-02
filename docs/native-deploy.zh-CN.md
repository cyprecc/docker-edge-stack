# 低配 VPS：免 Docker 安装

**一台干净的 1 vCPU / 1 GiB VPS，先用 VLESS + 私有后台。** 已有 Docker、没有内存压力时直接用发布好的镜像（或 `deploy.sh --no-build --image ...`），不必为省内存而迁移，不建议在小机上现场构建镜像。免 Docker 路线省去 Docker daemon、containerd 和镜像层，代理内核和后台本身的开销仍在。

作为参考：本地 Linux/arm64 的 Docker 版在 **1 vCPU / 1 GiB** 限额下，默认 VLESS 和私有后台通过健康检查。容器内存读数会随启动时的缓存和采样时点变化，**不含宿主 OS、Docker daemon 和其他应用，不是并发或吞吐保证**。已有业务的机器先看 `free -h` 的 `available`，不要只看总内存。

## GitHub 一键新装

面向带 systemd 的 Debian/Ubuntu（Linux `amd64` / `arm64`）。同一个脚本自动识别架构，不需要 Git、Docker、Node.js 或编译器。下面使用 [v2.0.2 的 GitHub Release](https://github.com/cyprecc/docker-edge-stack/releases/tag/v2.0.2) 的安装附件。精简系统若没有 `curl`，先运行 `sudo apt-get update && sudo apt-get install -y ca-certificates curl`。

```bash
curl -fL https://github.com/cyprecc/docker-edge-stack/releases/download/v2.0.2/edge-stack-install.sh -o edge-stack-install.sh && sudo bash ./edge-stack-install.sh
```

建议在自己的目录下载，确认仓库和版本后执行；Release 同时提供 `edge-stack-install.sh.sha256`，将其下载到同一目录后可用 `sha256sum -c edge-stack-install.sh.sha256` 检查文件传输是否完整。已登录 root 的话去掉 `sudo`。安装器默认尝试识别公网 IPv4；云 NAT 下识别不了时，在执行命令末尾加 `--ip 203.0.113.10` 并换成实际公网地址。域名可传 `--domain edge.example.com`，其他参数见 `bash ./edge-stack-install.sh --help`。

### 从源码安装或自行打包

可信源码目录中可直接运行 `sudo ./install-native.sh --ip 203.0.113.10`。如果 VPS 不方便 clone，也可在开发机用 `bash scripts/package-native.sh dist/native` 打包，再把生成的单文件传到 VPS 安装。

两种入口调用同一套安装逻辑。安装器用 apt 补齐系统工具（含 Python 3.10+），从上游下载并校验固定 SHA-256 的预编译文件。默认只下载 Xray、Caddy 和独立的 Supervisor 管理包；不运行系统级 `supervisor.service`。脚本不会修改 SSH、sysctl、防火墙或 swap。

- 默认节点 **443/TCP**，在云防火墙只放行实际启用的节点端口，不要放行面板端口。
- 指定 `--domain edge.example.com` 时，域名 A 记录应指向 VPS 公网 IP；它是节点地址，不会把面板发布到公网。默认不需要 TCP 80。
- 新装时用 `--protocols vless,ss2022` 或 `--protocols all` 下载对应内核；未下载的内核不能只改 `EDGE_PROTOCOLS` 启用。1 GiB 小机不建议一开始全开，尤其是多个额外 Hysteria2 入站，它们各自运行一个进程。端口冲突可传 `--vless-port`、`--panel-port`、`--ss-port`、`--hy2-port`。
- 与 Docker 版共用私有后台、设备凭据、导出、撤销和出站 ACL。安装器仅接管自己的 `/opt/edge-stack`、`/etc/edge-stack` 和 systemd 单元。它是**新装入口**，不会自动迁移 Docker 目录、覆盖已有安装或接管 Nginx。公网后台/独立 HTTPS 订阅仍优先使用已有 Compose 部署流程。

从你的电脑建立隧道，然后打开 `http://127.0.0.1:2087/manage/`：

```bash
ssh -N -L 127.0.0.1:2087:127.0.0.1:2087 USER@VPS
```

VPS 运维命令：

```bash
sudo edge-stack credentials       # 含密码，勿分享
sudo edge-stack status
sudo edge-stack health
sudo edge-stack restart           # 读取 /etc/edge-stack/edge.env 重新生成配置
sudo journalctl -u edge-stack -n 60
sudo edge-stack logs              # 各内核滚动日志
```

状态和凭据保存在 `/var/lib/edge-stack`；安装失败时文件保留。排障后启动并通过 `sudo edge-stack health`，再用 `sudo systemctl enable edge-stack` 开机启动。备份前先 `sudo systemctl stop edge-stack`，备份 `/etc/edge-stack` 和 `/var/lib/edge-stack` 两个目录，再启动；归档含密钥、证书和数据库。移除服务前先备份，再用 `sudo systemctl disable --now edge-stack` 停用；不要为卸载而直接删数据目录。当前未提供原生版自动升级/跨部署迁移脚本。

## 发布安装脚本（维护者）

将包含本工作流的提交推到 GitHub 后，推送目标版本的 `v*` 标签。`.github/workflows/native-release.yml` 自动在对应 GitHub Release 上传 `edge-stack-install.sh` 和 `edge-stack-install.sh.sha256`，不依赖 Docker 镜像发布 job 或 Docker Hub 凭据。版本链接以实际 Release 附件为准；不要拿源码里的 `install-native.sh` 当独立附件，它还需要同版本的模板和管理代码。

## Swap 怎么配

先执行 `free -h` 和 `swapon --show`。已有 swap 不用重复建；没有 swap 且磁盘空间、文件系统与 VPS 虚拟化允许时，按系统或云厂商文档加 **约 1 GiB**，磁盘充裕可用到 2 GiB。它能缓冲安装和峰值，**不能提高并发或替代 RAM**。用 `vmstat 1` 看 `si/so`；持续换页并伴随延迟或 OOM 时，先关不用的协议和入站，再考虑加内存。安装器不自动改 `/etc/fstab`。
