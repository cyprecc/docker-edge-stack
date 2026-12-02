# EdgeStack 2.2：移动后台、协议目录和升级

2.2 把后台改成手机底栏和卡片列表；桌面仍用侧栏和表格。账号设置接受任意长度的非空密码（上限 256 个 UTF-8 字节）；原密码、设备凭据和七天会话机制不变。不建议给公网可访问的后台使用易猜密码。首次认领、重置账号和受限来源直连见 [2.1 文档](upgrade-2.1.zh-CN.md)。

## 为什么新装只看到 VLESS、Trojan 和 VMess？

默认只启动 Xray，保持低资源占用；三个名字不是全部协议。2.2 在「入站 → 全部 10 种协议」显示完整目录和启用状态，向导只列本机可创建的模板。支持以下四组：

| 开关 | 管理后台模板 | 导入备注 |
| --- | --- | --- |
| `vless` | VLESS REALITY、Trojan TLS、VLESS TLS/WS、VMess TLS/WS、**VLESS TLS/XHTTP** | XHTTP 为 HTTP/2 `stream-up`，用 Xray JSON 或支持 XHTTP 的 Mihomo Provider；WS 旧节点不变。 |
| `ss2022` | Shadowsocks 2022、Shadowsocks AEAD | 优先 SS2022 多用户；AEAD 仅供旧客户端，每条入站一个有效设备。 |
| `hysteria2` | Hysteria2 | 托管入站优先用带证书固定值的配置。 |
| `singbox` | **AnyTLS、TUIC v5** | sing-box 1.13+ JSON 或 Mihomo Provider；与 XHTTP 一样，自签证书时不生成不带固定值的通用扫码链接。 |

`singbox` 只在至少一条 AnyTLS/TUIC 入站有有效设备时启动，两种协议共用同一进程，撤销最后一个设备后停止。它不新增默认公共端口，不写入原有订阅；端口由向导按实际 TCP/UDP 占用预填，也可手改。暴露新端口前检查 VPS 防火墙和云安全组。证书自动生成并固定，也可挂载与节点地址匹配的受信 `tls/fullchain.pem` 和 `tls/privkey.pem`。

## 已安装：任选对应方式

只升级就省略 `--enable-protocols`，沿用当前已启用的协议；新版 `--enable-protocols` 只**增加**，不移除已有内核。若不想一次全开，小机器可先用 `--enable-protocols singbox`。新装才使用 `--protocols`。新增核心的默认端口若已占用，安装器会选一个空闲端口；已有节点端口不变。如果接下来还要用 `--firewall` 自动管理高位端口，旧防火墙助手应一并更新（加 `--firewall` 或用新版独立附件）。

### Docker 一键安装

在 VPS 上执行；容器名不是 `edge-stack` 时加 `--name`。Docker Hub 不便时，把以下两个镜像名都替换成 `ghcr.io/cyprecc/edge-stack:2.2.0`。

```bash
sudo docker run --rm --network none --entrypoint cat holliscc/edge-stack:2.2.0 /usr/local/bin/edge-install > edge-docker-install.sh \
  && sudo bash ./edge-docker-install.sh --image holliscc/edge-stack:2.2.0 --upgrade --enable-protocols all
```

旧容器改名留存，停机归档在数据目录的上一级，路径由安装器打印。

### 免 Docker

支持 Debian/Ubuntu、Alpine 3.22+、Oracle Linux 9+（amd64/arm64）。新增内核按选择下载。

```bash
curl -fsSL https://github.com/cyprecc/docker-edge-stack/releases/download/v2.2.0/edge-stack-install.sh -o edge-stack-install.sh \
  && sudo bash ./edge-stack-install.sh --upgrade --enable-protocols all
```

原生备份包含旧程序、服务定义、CLI 和升级前的状态归档，路径形如 `/opt/edge-stack-backup.…`。

### Docker Compose

在原工作目录，先备份，再将干净的代码树快进到发布版。下面显式启用全部协议；只升级可以省略 `--protocols all`，并确保 `.env` 的 `EDGE_PROTOCOLS` 是原来的**具体列表**（旧版的 `all` 在新版会额外包括 sing-box）。

```bash
sudo ./scripts/backup.sh
git fetch origin main --tags
git merge --ff-only v2.2.0
sudo ./deploy.sh --non-interactive --no-build --image holliscc/edge-stack:2.2.0 --protocols all
```

升级后检查 `/manage/` 和已有客户端。**如果要回到 2.1.x，先停止新版，恢复升级前配套的数据和配置，再启动旧程序。** 旧版不识别这次新增的入站类型；不要直接拿新版数据库启动旧版。VPS 上已是 root 时可去掉 `sudo`。

## 可用性：哪些是实测，哪些还不是

本次在隔离网络验证了 XHTTP（Xray、Mihomo）及 AnyTLS/TUIC（sing-box、Mihomo）的真实转发和自签证书固定；未在具体运营商线路验证抗封。一个 VPS 上的备用协议能应对部分传输故障，**不能应对该 VPS 的 IP 整体不可达**。优先准备 TCP 和 UDP 两类入口，而不是在同一 IP 上堆叠同类协议。

| 协议/能力 | 依据与本版决定 |
| --- | --- |
| VLESS REALITY | 已捆绑 [Xray 26.11.9](https://github.com/XTLS/Xray-core/releases/tag/v26.11.9)；保持客户端 `chrome` 兼容默认，不随机切换指纹。[上游 #7259](https://github.com/XTLS/Xray-core/issues/7259) 给出了旧指纹与部分服务端版本不兼容的报告。发行说明是上游观测，不是 Chrome 指纹永久有效的证据。 |
| VLESS XHTTP、Trojan、WS | [XHTTP 上游讨论](https://github.com/XTLS/Xray-core/discussions/4113) 介绍了传输与填充机制。XHTTP/H2 作为独立模板，用新版 Xray 和 Mihomo 验证过；不替换已有 Trojan 或 WS。没采用会让常见客户端导入失败的额外实验参数。 |
| Hysteria2、TUIC | [USENIX Security 2025 的测量](https://www.usenix.org/conference/usenixsecurity25/presentation/zohaib) 与 [GFW Report 的 X 通报](https://x.com/gfw_report/status/1950823681157898570) 记录了特定 SNI 的 QUIC Initial 过滤；不能推断所有 UDP 或每一条 Hysteria2/TUIC 节点。Hysteria2 维持当前 Salamander 配置：上游 [Gecko 文档](https://hysteria.network/docs/advanced/Full-Server-Config/#obfuscation) 仍标为实验，[sing-box #4171](https://github.com/SagerNet/sing-box/issues/4171) 记录过客户端导入不兼容。TUIC 用固定 Cubic，并默认关闭 0-RTT。 |
| AnyTLS | [协议说明](https://github.com/anytls/anytls-go/blob/main/docs/protocol.md) 定义了内置填充和会话行为。实测的是互通，暂不从论坛同步填充方案，也不把理论效果写作运营商实测。 |
| Shadowsocks 2022 / AEAD | [USENIX Security 2023 的测量](https://www.usenix.org/conference/usenixsecurity23/presentation/wu-mingshi) 表明完全加密的流量仍可能被分类；不把换加密套件或端口当作充分的可用性方案。保持旧 AEAD 兼容并提供独立设备可撤销的 SS2022。 |

遇到掉线，先区分同一设备在 Wi‑Fi 和蜂窝网下是 **TCP/UDP 连不上、TLS/协议握手失败，还是传输慢**。可在两条网络上分别记下握手成功率、掉线次数和日期，再决定保留哪条备用入口。不要从一次测速推出长期结论。
