# EdgeStack：看清入口、转发和出口

从 **EdgeStack 2.3** 起提供以下诊断。默认不改安装模式、协议选择、端口、设备凭据或管理后台访问方式。已有部署请按 [正式版升级命令](upgrade-2.3.zh-CN.md#vps-上升级按原安装方式选一条) 更新。旧的 `v2.2.0` 镜像不含 `doctor`。

## 先确定哪一层失效

| 问题 | 怎么确认 | 不能推出什么 |
| --- | --- | --- |
| 配置正确、服务在运行吗？ | `edge status` / 自动健康检查；`edge doctor` 再核对预期 TCP/UDP 监听归属、后台是否仍为回环和证书文件的到期/固定值 | 健康不代表公网可达；读不到 PID 时显示未核对，不把第三方占端口当 EdgeStack 正常 |
| VPS 自己的公网出口是什么？ | `edge doctor --egress`，不经节点、也不使用显式环境代理 | 不是任意协议的转发出口；路由/云 NAT 仍会影响结果 |
| 某条节点能认证和转发吗？ | `edge doctor --device ID`。设备 ID 在管理后台相应节点的导入页复制；传统节点可用 `--base vless`、`--base ss2022` 或 `--base hysteria2` | 测的是 VPS 内回环发起的实际 HTTPS 转发，不经过客户端网络和公网入口；本机客户端就绪不能代替节点认证 |
| 手机上的线路、应用 UDP 或公网 IPv6 能用吗？ | 从真实客户端经原入口测试；Orbit 可按节点查看 HTTP CONNECT、SOCKS5、UDP 回包和双栈出口观察 | 回环成功、VPS 套接字可见、QUIC 外层成功都不能单独证明这些能力 |

Docker 示例（服务名称不同就用你的实际名称）：

```sh
sudo docker compose exec edge-stack edge doctor
sudo docker compose exec edge-stack edge doctor --egress --json
sudo docker compose exec edge-stack edge doctor --device DEVICE_ID
```

原生将 `sudo docker compose exec edge-stack edge` 换成 `sudo edge-stack`；一键容器可用 `sudo docker exec edge-stack edge`。

默认检查只读且不出公网。只有明确使用 `--egress`、`--device` 或 `--base` 才会联系固定的 HTTPS 回显服务。节点探测用校验过的同系列客户端，临时配置只在本机私有目录中，SOCKS 入口开在回环、要求随机账号，不在日志或报告打印设备凭据。成功时按 IPv4/IPv6 分别显示两处、一处、结果不一致或无证据；某一个家族有成功记录即可证明**本次至少一次 TCP 转发**，不把另一家族记成通过。应用 UDP 和从公网访问的结果始终另算。第三方回显偶发错误不参与自动容器健康判定。

## 要固定出口时再设本机源地址

- `EDGE_PUBLIC_IP` 是客户端连接的**公布入口**；`EDGE_EGRESS_IPV4` 是转发连接使用的**本地源 IPv4**。**只在 VPS 已确实分配该地址，并知道云厂商如何做出口 NAT 时设置。** 未配置继续走原系统路由，无需改端口、域名或客户端配置。
- Compose 在 `.env` 添加 `EDGE_EGRESS_IPV4=本地网卡实际有的 IPv4`，备份后用 2.3 或更新版本重建容器。新版 Compose 部署/升级脚本在重建前验证本地地址和镜像支持，保留该设置。不要用公开的 2.2.0 镜像来维持此绑定，它会忽略该变量。一键 Docker 或原生安装器可显式传 `--egress-ipv4 本地IPv4`，既可用于新装，也可与新版 `--upgrade` 共用（修改前先预检并保留备份）；不传保留既有设置。先检查 `ip -4 addr`，不要把外部 IP 查询结果直接填进去。
- 没有该本地地址时拒绝启动新配置，不另选一个地址。如启用绑定，**客户端转发的 IPv6 目的地会拒绝**；不靠 IPv6 另找出口。它不是整个 VPS 的网络开关：管理后台、系统流量、DNS 引导和 REALITY 的伪装握手不受这项转发绑定统管。不能把它说成操作系统级封锁或 NAT 规则。
- 生效后先运行 `doctor` 核对本机地址，再用 `--device` 看回显。两个本地源地址背后可能是同一个公网 NAT。要恢复默认路由，Compose 移除此变量再重建；一键部署用新版安装器 `--upgrade --egress-ipv4 auto`。不必删除节点或换密钥。

## SOCKS5 和现有协议

EdgeStack 不开新的公网 SOCKS5。诊断临时入口与对外业务入站不是一回事。设备需要 SOCKS5 时可使用 Orbit 的本机代理端口，或已有的受信网络代理。若目标是经外部 SOCKS5 落地，Orbit 可用 EdgeStack 节点作前置再到已有 SOCKS5 出口，分别验 TCP 和应用 UDP；不会在上游链不通时承诺退出到 VPS 直连。本版没有把任意外部 SOCKS5 变成全站上游设置。

Trojan、VLESS/WS、VMess/WS 新增可保留 SPKI 的 sing-box JSON（旧运行状态无 SPKI 时用内嵌公共证书），使 Orbit 原生连接不必关闭 TLS 验证。VMess 的 sing-box 导出明确使用实测能转发的 AES-128-GCM，不改原导出或服务端。VLESS REALITY 同时可下载 Xray JSON；不删除 Vision。XHTTP 仍为 Xray/Mihomo，不假装能跑在 stock sing-box。后台可以下载配套公共证书，不包含服务端私钥。

验收：隔离 Docker 上所有 10 个托管模板和 3 个传统入口完成实际回环客户端 HTTPS/IPv4 探测；IPv6 未观察到。在另一个无外网的 Docker 网络里，10 个模板均从第二个已分配的 IPv4 完成 TCP 转发，目标服务验证了源地址；本机无显式代理的请求仍用原地址。另用实际 sing-box 客户端验证了新增的三个自签 TLS JSON：正确 SPKI/配套证书完成转发，错误 SPKI 被拒绝。不代表生产公网 IPv6、任意 UDP、云厂商 NAT 或所有客户端线路通过。

部署验收：在隔离环境验证了 Docker 一键升级和 Alpine 3.22/OpenRC 原生升级：保留已有绑定、拒绝未分配地址、显式恢复系统路由，再用匹配的旧程序与备份回退；前后旧 VLESS 链接一致。Compose 部署保留 `.env` 的绑定，选错不支持的镜像时在替换容器前报错。Docker amd64 也在模拟环境完成启动与本机 `doctor`，不等同于全协议或其它发行版的生产验收。
