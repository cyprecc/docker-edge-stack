# EdgeStack 2.0：产品与开发方案

目标：保留 EdgeStack 一套 Compose、安装简单、可与既有 Nginx 共存的特点，做出类似 3x-ui 的节点管理体验。VPS 可用 IP 或域名直连；重点是减少不必要的公网暴露、降低凭据泄露风险、验证各协议在真实客户端上的表现，不承诺隐藏 IP、无法被识别或永不被封。

本文件描述**交付路线**。当前私有 `/manage/` 已支持 VLESS REALITY、Shadowsocks 2022、Hysteria2，并新增 Trojan TLS、VLESS TLS/WebSocket、VMess TLS/WebSocket 和传统 Shadowsocks AEAD。托管节点可以创建入站、分配凭据、导入、撤销、回滚；旧导出页保留。尚未交付的功能以 README 为准。

## 1. 后台页面与操作流程

| 页面 | 显示内容与操作 |
| --- | --- |
| 登录 / 初始化 | 安装生成随机初始密码，通过本机命令领取，不出现在部署日志里。首次登录改密；支持私网或 SSH 隧道访问。按账号及来源限速，限制失败尝试，支持主动退出和注销会话。 |
| 概览 | 各内核、监听、证书有效期、最近一次应用结果、CPU/内存和启用入站；显著区分「本机健康」和「客户端实测可用」。 |
| 入站 | 新建向导：选模板 → 选监听和节点对外地址 → 检查端口/TLS → 预览变更 → 应用。支持复制、停用、编辑、查看历史与回滚。普通视图只显示常用字段，专家模式仍须通过类型校验。 |
| 客户端 / 设备 | 为设备分别分配凭据，可给同一设备选多个入站；显示有效期、协议级用量、最后观测时间；支持轮换、停用和删除。界面区分「禁止新连接」和「断开现有会话」，后者仅在内核实测支持时开放。 |
| 导入 / 分享 | 先选客户端及版本，再展示兼容节点列表、复制链接、二维码、配置下载或 HTTPS 订阅。缺失能力时解释原因或提供兼容模板，不输出无法使用的配置。默认本地下载，需远程更新时才启用公开订阅。 |
| 证书与暴露 | 查看每个监听的地址、TCP/UDP、谁占用、哪些管理服务仅本机可达；展示 DNS、证书签发/续期、Nginx 证书转发状态。修改前显示会新增或关闭哪些入口。 |
| 诊断与日志 | 将失败分为 DNS、传输、TLS、认证、实际数据传输五层；提供脱敏诊断包。记录配置操作与失败次数，不保存流量内容、订阅令牌、私钥或完整客户端配置。 |
| 备份与设置 | 导出加密备份、预览迁移/恢复、查看版本与执行回滚；管理会话时长、自动订阅策略、审计保留期。面板不直接改 SSH、防火墙、BBR 或 swap，不挂载 Docker socket。 |

导航采用「概览 / 入站 / 客户端 / 导入 / 运维」，窄屏折叠侧栏。概览固定提供「新建入站」按钮；入站详情分「配置」「设备」「变更历史」；设备详情直接打开导入抽屉，不另建节点。诊断、证书、备份和设置归到运维页。

关键路径：**新建入站 → 创建设备 → 选客户端 → 导入并连通 → 撤销单个设备**。开关语义要明确：取消订阅链接只阻止以后下载；撤销节点凭据才会阻止客户端用旧配置重新连入。使用键盘能完成主要操作，移动端能扫码/复制，不依赖外部字体、CDN 或分析脚本。

## 2. 一键部署流程

一套入口：`deploy.sh` 交互向导以及等价的 `--non-interactive` 参数。顺序为**检查依赖和环境 → 选择对外地址与协议 → 输出端口及副作用清单 → 应用 → 健康检查 → 显示本地管理入口与领取凭据的命令**。`--dry-run` 只读，不安装软件、不停旧容器、不写 `.env`/配置、不重载 Nginx、不输出凭据。仅在显式选项开启后才执行 Docker 安装或宿主机调整。

| 方式 | 必要输入、外露范围与访问方式 |
| --- | --- |
| **IP 直连** | 自动尝试读取本机公网 IPv4；NAT、多网卡或云主机发现失败时用 `--ip` 指定客户端实际可达的地址。它是广告地址，不要求 NAT 公网 IP 存在于本机网卡。无需域名和 ACME。只发布所选节点；用链接、二维码或离线文件导入。当前源码的新装入口均默认回环后台（SSH 隧道访问）；Docker 安装器仅在新装显式传 `--panel-access public` 时才公开管理端，绑定域名不会把私有后台变为公网后台。旧部署的访问模式不会自动迁移。 |
| **域名直连** | 传 `--domain`，A 记录指向 VPS；同时检查可能影响到达的 AAAA。域名作为节点地址，不等于隐藏 IP，也不会自动暴露面板。选用需要证书的模板时才启动 TLS/ACME。 |
| **域名 + HTTPS 订阅** | 需要自动更新订阅时显式启用。独立 HTTPS 站点只响应有效订阅，不提供管理页、指标或 `/healthz`；私有面板仍通过 SSH/私网访问。先支持 Caddy HTTP-01。若宿主机 Nginx 占用 80，预览后使用可审查的 ACME 路径转发，Caddy 的后端 HTTP 只监听回环；不覆盖已有虚拟主机。若已有反代统一托管证书，后续提供手动接入方式。 |
| **已有部署迁移** | 读取 `.env` 和 `data/`，先列出当前端口、启用协议、面板/订阅行为和迁移差异。保留原有凭据、证书和订阅，除非管理员明确选择改动。切换到私有模式时，可保留原 HTTPS 订阅地址而移除公网后台；旧明文 IP 订阅应迁移为本地导出或 HTTPS。 |

Compose 部署要求 Linux、Docker Engine + Compose、Python 3 和 `iproute2`；小机器可在 Debian / Ubuntu、Alpine 3.22+（OpenRC）和 Oracle Linux 9+（systemd）使用[原生安装器](native-deploy.zh-CN.md)，不需要 Docker。两条路线面向 Linux amd64/arm64。端口表以实际的 TCP、UDP、绑定地址和端口为准，TCP/UDP 同号可共用；使用 HTTP/3 的入口必须与已有 UDP 监听协调。防火墙/云安全组的修改分别确认；默认不写 SSH、sysctl、swap、防火墙，不给未用服务加放行规则。修改已有部署时尽可能完成预检与构建后再替换容器。

## 3. 协议与导入

### 协议目录

| 档位 | 协议与边界 |
| --- | --- |
| 首批 | Xray VLESS REALITY/TCP；保留已有 Hysteria2 与 Shadowsocks 2022。VLESS 先做完整独立客户端管理；Hysteria2 新模板优先公信证书，只有实测支持的导出可使用证书固定；旧节点不强制改证书信任方式。 |
| 主流扩展 | VLESS 自有域名 TLS/WebSocket、Trojan、Shadowsocks AEAD、VMess 兼容模式；评估用有支持的内核实现 SS2022 多用户。TLS 模板可与自有站点共存，代理后端不公开；验证认证及反代行为后才设为稳定。 |
| 按需扩展 | XHTTP、gRPC 属于传输组合，不单独算作代理协议；TUIC、AnyTLS、NaïveProxy、WireGuard、MTProto 通过独立模板或适配器接入。WireGuard 提供独立 `.conf`/二维码，不塞进通用代理订阅；HTTP/SOCKS 默认只开放给本机/私网。未维护或不可安全配置的组合不列为稳定。 |

以 `内核 × 版本 × 协议/传输 × TLS × 客户端/版本 × 导入格式` 维护能力表，状态为「已实测」「实验」「不支持」。支持某个协议不代表支持它的每种传输、证书配置或订阅格式。例如 [Mihomo 文档](https://wiki.metacubex.one/en/config/proxies/vless/)列出 XHTTP，但[标准 sing-box 传输文档](https://sing-box.sagernet.org/configuration/shared/v2ray-transport/)并未列出；Hiddify 等分支单独判断。

| 客户端族 | 首选交付格式；正式支持以实测矩阵为准 |
| --- | --- |
| Shadowrocket、v2rayN / v2rayNG | 单节点 URI、二维码、按兼容项过滤的 Base64 订阅；必要时提供 Xray JSON。 |
| Clash Verge / Mihomo、Stash | 分客户端验证的 YAML；优先提供仅包含节点的 provider 文件，不覆盖既有 DNS 和规则。 |
| sing-box、Hiddify | 对应版本的 JSON 配置或客户端支持的订阅；区分官方内核与分支。 |
| Quantumult X、Surge、Loon | 各自的原生节点行或远程节点格式；按客户端版本过滤。 |

同一份入站、设备凭据和对外地址经各格式渲染，不通过第三方订阅转换服务。版本未知时提供手动选择与保守导出，不靠 User-Agent 猜测作为唯一入口。订阅令牌与节点凭据独立，可单独撤销、轮换；仅允许 HTTPS 远程订阅。禁止把令牌写入服务器、反代、错误报告或访问日志；不在后台外加载跟踪资源。

## 4. 安全与可用性

- **减少扫描面。** 默认不把管理、内核 API、指标和调试接口暴露在公网；本机 HTTP 管理只走 SSH 隧道或等效私网的受保护连接。外网验收时同时验证 IPv4/IPv6、错误凭据与未知路径，不以「换一个隐蔽端口」代替隔离和认证。
- **限制节点被用作内网入口。** [Xray Freedom](https://xtls.github.io/en/config/outbounds/freedom.html#finalruleobject) 在当前固定版本中已有最终目的 IP 的私网检查，不再叠一套 DNS 过滤。[shadowsocks-rust 的服务端出站 ACL](https://github.com/shadowsocks/shadowsocks-rust/tree/v1.25.0#acl) 与 [Hysteria2 的 CIDR 规则](https://hysteria.network/docs/advanced/ACL/)用于独立内核，基础和托管入站共用规则。匹配目标 IP 而不只看域名，不下载地理库、不拦公共 DNS。它们不是宿主防火墙，绑定全局地址的内部服务仍应单独隔离。
- **降低暴露，不保证不可识别。** 普通 HTTPS 页面不能证明有效代理流量与网页流量不可区分。保留 TCP 与 UDP 选项；网络表现按所有者授权的节点做端到端测试，比较实际传输和持续可达性。短期异常、某个社区个案或超时不当作封锁证据。同一 IP 的多端口不是 IP 级容灾。
- **如何读社区观测。** [GFW Report 在 X 的研究摘要](https://x.com/gfw_report/status/1950823681157898570)对应下方 USENIX 2025 论文：研究者在特定链路测得部分 QUIC 连接可因 SNI 而被过滤，不能据此判断某个 Hysteria2 节点或整段 IP 是否被封。
- **不追逐不稳定技巧。** 参考 [USENIX 全加密流量测量](https://www.usenix.org/conference/usenixsecurity23/presentation/wu-mingshi)、[USENIX QUIC 测量](https://www.usenix.org/conference/usenixsecurity25/presentation/zohaib)、[2026 年 11 月的 VPS 抽样](https://fand.dev/notes/security/one-in-eight/)与 [Xray XHTTP 技术说明](https://github.com/XTLS/Xray-core/discussions/4113)。前两者是同行评审测量，VPS 抽样覆盖两家商家一天、不是因果证明，上游文档不等于独立实测。[近期的 QUIC 社区观测](https://github.com/net4people/bbs/issues/689)也仅代表特定目标和时间。[CircumVolve](https://gfw.report/publications/ccs26/en/)是研究原型，不纳入生产部署。不做自动改包、批量扫描第三方或「防封百分比」排名。

## 5. 架构与发布

- **管理面**：独立 Python Web 服务、SQLite（迁移脚本、外键、事务），同源网页和 `/api/v1`，会话及 CSRF 校验，密钥文件/数据库仅服务账号可读。优先用服务端页面加少量 JS，前端无外部运行时依赖。借鉴 [3x-ui](https://github.com/MHSanaei/3x-ui) 的入站/客户端流程、[Hiddify](https://github.com/hiddify/Hiddify-Manager) 的多内核能力表和 [Remnawave](https://docs.rw/learn-en/templates/) 的订阅模板，不复制其 GPL/AGPL 源码。
- **数据面**：保留 Xray、Hysteria2、shadowsocks-rust 和 Caddy；按需增加 sing-box 等独立进程/镜像。内核适配器具备 `render/validate/apply/health/revoke/stats` 能力声明。仅把受版本约束的命令与数据卷交给运维组件，逐步按服务分权。不把 SQLite 当成内核运行配置，也不把私钥写进公开导出。EdgeStack 自有代码维持 MIT，第三方组件保留许可证和声明。
- **配置事务**：取得应用锁 → 渲染候选版本 → 内核预校验 → 应用受影响服务 → 健康检查 → 提交活动版本；失败恢复上一版，记录失败原因。不支持无损重载的内核明确提示短时间中断。发布固定镜像版本和校验值，多架构 CI 验证，不自动把 `latest` 推到现有 VPS。

首版数据模型：`inbound`（内核/模板/监听/状态）、`device`（名称/有效期）、`device_credential`（设备与入站的关联凭据）、`subscription`（令牌摘要/格式/吊销状态）、`config_revision`（运行版本/应用结果）和 `audit_event`。列表 API 不返回密钥；只有经过认证的导出操作返回所选设备所需的最少凭据。入站编辑先请求预览，再按预览版本应用；并发修改返回冲突，页面提示刷新，而不是覆盖他人的更改。

## 6. 实施顺序与验收

1. **部署底座**：回环管理、IP/域名地址拆分、可选公开订阅、TCP/UDP 端口预检、只读 dry-run、宿主机改动显式化；不静默改变旧用户的订阅/密钥。验证私有端口不能从容器非回环地址访问；公开订阅端口上不出现后台。
2. **后台纵向切片**：登录、概览、入站、设备、导入与回滚；VLESS 从创建到撤销实测。接入旧 `.env` 和 `data/` 的只读迁移预览，不擅自停用 SS2022/Hysteria2。验证 A 的旧凭据失效而 B 仍可使用，失败配置能恢复上一版。
3. **扩协议和格式**：按能力表扩展。每组稳定组合需通过固定版本配置检查、Linux 中真客户端握手和数据传输；GUI 还需真机导入检查。不把二维码生成成功当成兼容通过。不支持用量采集/强制配额的协议不展示可执行配额开关。
4. **运维交付**：升级/恢复演练、备份权限、日志脱敏、证书续期、双架构集成、故障排查文档。不把部署数据或凭据提交 Git。

### 更新 GitHub 仓库

维护者登录后先确认完整的 `owner/repo` 地址与写权限；若与当前 `origin` 不同，先核对是否为同一项目及目标分支，再按确认的地址推送开发分支并走 PR。不自动改远端或直接覆盖 `main`。合并会触发现有多架构镜像发布流程，发布前先确认 CI 结果与目标镜像命名空间。
