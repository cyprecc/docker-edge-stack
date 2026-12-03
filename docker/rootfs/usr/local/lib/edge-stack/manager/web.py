"""Same-origin console served through a private Unix socket."""
from __future__ import annotations

import datetime as dt
import hmac
import os
import re
import secrets
import socket
import socketserver
import subprocess
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import edge
from manager import exports, presets, store
from manager.access import Access
from manager.auth import Auth
from manager.service import FIELDS, Manager, listeners
from manager.store import Error

WEB_ROOT = edge.TEMPLATE.parent / "manager"
SOCKET = edge.MANAGER_SOCKET

NAV_ICONS = {
    "": '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="2" y="2" width="5" height="5" rx="1.2" stroke="currentColor" stroke-width="1.4"/><rect x="9" y="2" width="5" height="5" rx="1.2" stroke="currentColor" stroke-width="1.4"/><rect x="2" y="9" width="5" height="5" rx="1.2" stroke="currentColor" stroke-width="1.4"/><rect x="9" y="9" width="5" height="5" rx="1.2" stroke="currentColor" stroke-width="1.4"/></svg>',
    "inbounds": '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2 5.5h12M2 10.5h12" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M5.5 2.5h5a1.4 1.4 0 0 1 1.4 1.4v8.2a1.4 1.4 0 0 1-1.4 1.4h-5A1.4 1.4 0 0 1 4.1 12V3.9A1.4 1.4 0 0 1 5.5 2.5Z" stroke="currentColor" stroke-width="1.4"/></svg>',
    "devices": '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><rect x="4" y="1.8" width="8" height="12.4" rx="1.6" stroke="currentColor" stroke-width="1.4"/><path d="M7 12.4h2" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>',
    "history": '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.4"/><path d="M8 5v3.2l2.2 1.4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>',
    "domain": '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><circle cx="8" cy="8" r="5.8" stroke="currentColor" stroke-width="1.4"/><path d="M2.2 8h11.6" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/><path d="M8 2.2c-2.7 2.4-2.7 9.2 0 11.6M8 2.2c2.7 2.4 2.7 9.2 0 11.6" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>',
}

DOWNLOAD_ICON = ('<svg viewBox="0 0 16 16" fill="none" aria-hidden="true">'
                 '<path d="M8 2.5v7m0 0 3-3m-3 3-3-3" stroke="currentColor" stroke-width="1.5" '
                 'stroke-linecap="round" stroke-linejoin="round"/>'
                 '<path d="M3 12.5h10" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>')


def hidden(name, value) -> str:
    return f'<input type="hidden" name="{name}" value="{escape(str(value))}">'


def badge(text: str, kind: str) -> str:
    return f'<span class="badge badge-{kind}">{escape(text)}</span>'


def table(headings: tuple[str, ...], rows: list[tuple], empty: str = "") -> str:
    if not rows:
        return f'<p class="muted">{empty}</p>'
    # Explicit roles preserve table semantics when narrow screens reflow the cells.
    head = "".join(f'<th scope="col" role="columnheader">{heading}</th>' for heading in headings)
    body = []
    for row in rows:
        cells = []
        for index, (heading, value) in enumerate(zip(headings, row)):
            if index in (0, len(headings) - 1):
                cls = "cell-title" if index == 0 else "cell-actions"
                cells.append(f'<td role="cell" class="{cls}">{value}</td>')
            else:
                cls = ' class="cell-status"' if heading == "状态" else ""
                cells.append(f'<td role="cell"{cls}><span class="cell-label" aria-hidden="true">{heading}</span>'
                             f'<span class="cell-value">{value}</span></td>')
        body.append('<tr role="row">' + "".join(cells) + "</tr>")
    return (f'<div class="table-scroll"><table role="table"><thead role="rowgroup"><tr role="row">{head}</tr></thead>'
            f'<tbody role="rowgroup">{"".join(body)}</tbody></table></div>')


def catalog(templates: tuple[str, ...]) -> str:
    groups = []
    for core, label in (("vless", "Xray"), ("ss2022", "shadowsocks-rust"), ("hysteria2", "Hysteria"), ("singbox", "sing-box")):
        kinds = [kind for kind in store.PROTOCOLS if store.requires(kind) == core]
        enabled = any(kind in templates for kind in kinds)
        status = badge("可创建", "ok") if enabled else badge("未启用", "off")
        items = "".join(f'<li class="chip{"" if enabled else " chip-off"}">{store.PROTOCOLS[kind][0]}</li>' for kind in kinds)
        groups.append(f'<div><h3>{label} {status}</h3><ul class="protocol-chips">{items}</ul></div>')
    return f'''<section class="box" id="protocols"><h2>完整协议目录 <span class="muted">{len(templates)} / {len(store.PROTOCOLS)} 可创建</span></h2>
        <div class="protocol-grid">{"".join(groups)}</div>
        <details class="tune"><summary>怎么启用更多协议？</summary>
        <p>在 VPS 上用新版 Docker 或原生安装器执行 <code>--upgrade --enable-protocols all</code>，
        也可只加 <code>ss2022</code>、<code>hysteria2</code> 或 <code>singbox</code>。
        Compose 部署请更新 <code>EDGE_PROTOCOLS</code> 并重建容器。</p>
        <p>AnyTLS 和 TUIC 共用 sing-box，添加有效设备后才监听。启用新入站后还需检查 VPS 和云防火墙。</p></details></section>'''


def short_date(timestamp: int) -> str:
    return dt.datetime.fromtimestamp(timestamp, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


class Console(HTTPServer):
    address_family = socket.AF_UNIX

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name = "edge-manager"
        self.server_port = 0

    def __init__(self, manager: Manager):
        self.manager = manager
        self.auth = Auth(manager.data)
        self.secret = secrets.token_bytes(32)
        self.login_attempts = {}
        self.template = (WEB_ROOT / "layout.html").read_text(encoding="utf-8")
        self.assets = {
            "/console.css": ("text/css; charset=utf-8", (WEB_ROOT / "console.css").read_bytes()),
            "/console.js": ("text/javascript; charset=utf-8", (WEB_ROOT / "console.js").read_bytes()),
        }
        super().__init__(str(SOCKET), Handler)


class Handler(Access, BaseHTTPRequestHandler):
    server: Console

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, _format, *args):
        # User labels, URLs and request bodies may contain credentials.
        pass

    def send(self, status, body, content_type="text/html; charset=utf-8", filename=None, *, console=True):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if content_type.startswith("text/html"):
            policy = "default-src 'self'; img-src 'self' data:; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
            if not console:  # The old download page still includes legacy inline assets.
                policy += "; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"
            self.send_header("Content-Security-Policy", policy)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def page(self, title: str, section: str, body: str, status: int = 200, *, guest=False):
        nav = "".join(
            f'<a href="{self.prefix}{url}"{aria}>{NAV_ICONS[url]}<span>{name}</span></a>'
            for name, url in (("概览", ""), ("入站", "inbounds"), ("设备", "devices"), ("设置", "domain"), ("版本", "history"))
            for aria in (' aria-current="page"' if url == section else "",)
        )
        logout = (f'<form class="logout" action="{self.prefix}logout" method="post">'
                  f'{hidden("token", self.csrf("logout"))}<button type="submit" class="secondary">退出登录</button></form>')
        content = (self.server.template.replace("{{PREFIX}}", self.prefix).replace("{{TITLE}}", title)
                   .replace("{{NAV}}", "" if guest else nav)
                   .replace("{{LAYOUT}}", "guest" if guest else "console")
                   .replace("{{LOGOUT}}", "" if guest else logout).replace("{{BODY}}", body))
        self.send(status, content)

    def error_page(self, exc: Error):
        self.page("操作未完成", "", f'<p class="notice">{escape(str(exc))}</p>'
                  f'<p><a class="button" href="{self.prefix}">返回管理后台</a></p>', exc.status)

    @property
    def manager(self) -> Manager:
        return self.server.manager

    def form(self, operation: str, revision: int, controls: str, button: str, *,
             secondary=False, danger=False) -> str:
        token = self.csrf("preview", revision)
        style = " danger" if danger else " secondary" if secondary else ""
        css = f' class="{style.strip()}"' if style else ""
        return (f'<form action="{self.prefix}preview" method="post">' + hidden("operation", operation)
                + hidden("revision", revision) + hidden("token", token) + controls
                + f'<button{css} type="submit">{button}</button></form>')

    def do_GET(self):
        self.prefix = edge.panel_prefix(self.manager.data)
        path = urlsplit(self.path).path
        try:
            # Keep old 2.2 bookmarks usable only while the default path is in use.
            # After customization neither /manage nor the old suffix reveals the new URL.
            default_prefix = f"/{edge.DEFAULT_PANEL_PATH}/"
            if path == self.prefix.rstrip("/") or (self.prefix == default_prefix and path in ("/manage", "/manage/")):
                return self.redirect(self.prefix)
            if path == "/":
                if not self.logged_in():
                    if self.prefix == default_prefix:
                        return self.redirect(self.prefix)
                    return self.send(404, "Not found", "text/plain")
                return self.download(path)
            if path.startswith(("/qr/", "/sub/")):
                if self.logged_in():
                    return self.download(path)
                return self.send(404, "Not found", "text/plain")
            if not path.startswith(self.prefix):
                return self.send(404, "Not found", "text/plain")
            route = path[len(self.prefix) - 1:]
            if route in self.server.assets:
                content_type, body = self.server.assets[route]
                return self.send(200, body, content_type)
            if not self.logged_in():
                _, claim = self.server.auth.identity()
                destination = self.prefix + ("setup" if claim else "login")
                return self.account_page(bool(claim)) if path == destination else self.redirect(destination)
            if route in ("/setup", "/login"):
                return self.redirect(self.prefix)
            path = route
            match = re.fullmatch(r"/devices/([a-f0-9]{32})(?:/([a-z0-9]+))?", path)
            if match:
                return self.device_export(*match.groups())
            if path in ("/", "/inbounds", "/devices", "/domain", "/history"):
                return self.screen(path)
            raise Error("没有这个页面。", 404)
        except Error as exc:
            self.error_page(exc)

    do_HEAD = do_GET

    def download(self, path: str):
        if path == "/":
            body = (self.manager.data / "panel/index.html").read_text(encoding="utf-8")
            return self.send(200, body.replace("{{CONSOLE_PATH}}", self.prefix), console=False)
        qr = re.fullmatch(r"/qr/(?:vless|ss|hy2|sub)\.png", path)
        sub = re.fullmatch(r"/sub/[0-9a-fA-F]{16,64}(?:\.qx\.txt|\.txt|\.yaml)", path)
        if qr or sub:
            file = self.manager.data / "panel" / path.lstrip("/")
            if file.is_file():
                return self.send(200, file.read_bytes(), "image/png" if qr else "text/plain; charset=utf-8")
        raise Error("没有这个页面。", 404)

    def screen(self, path: str):
        number, state, revoked, history = self.manager.snapshot()
        runtime = self.manager.runtime
        inbounds = store.inbounds_for(runtime, state)
        templates = store.available_protocols(runtime)
        devices = [store.device_view(item, revoked) for item in state["devices"]]
        if path == "/":
            enabled = sum(store.inbound_active(runtime, item) for item in inbounds)
            count = sum(item["active"] for item in devices)
            host = escape(runtime["node_host"])
            manage_url = escape(runtime["panel_url"] + self.prefix.lstrip("/"))
            if runtime["panel_access"] == "public":
                access_label = "域名直连" if runtime.get("domain") else "IP 直连"
            else:
                access_label = {"private": "SSH 隧道", "direct": "限制来源直连"}[runtime["panel_access"]]
            bound = runtime.get("domain", "")
            domain_cell = escape(bound) if bound else f'<a href="{self.prefix}domain">未绑定，去绑定</a>'
            protocols = "".join(f'<span class="chip">{store.PROTOCOLS[kind][0]}</span>' for kind in templates)
            self.page("概览", "", f'''
                <p class="subtitle">管理入站、独立设备凭据和客户端导入配置。</p>
                <div class="stats">
                  <section><span>已启用入站</span><strong data-count="{enabled}">{enabled}</strong></section>
                  <section><span>未撤销设备</span><strong data-count="{count}">{count}</strong></section>
                  <section><span>当前配置版本</span><strong>#{number}</strong></section>
                </div>
                <section class="box"><h2>当前部署</h2><dl><dt>节点公布入口</dt><dd class="mono">{host}</dd>
                <dt>转发出站配置</dt><dd>{escape(runtime.get("egress_ipv4", "")) + "（本机 IPv4，非 NAT 后地址）" if runtime.get("egress_ipv4") else "跟随 VPS 系统路由"}</dd>
                <dt>域名</dt><dd class="mono">{domain_cell}</dd>
                <dt>后台访问</dt><dd>{access_label} · <span class="mono">{manage_url}</span></dd>
                <dt>可创建协议</dt><dd>{protocols}<br><a href="{self.prefix}inbounds#protocols">查看完整目录</a></dd></dl>
                <p class="muted">节点地址是公布的入口，不等于 VPS 或代理的实际出口 IP。这里不代表客户端线路实测结果。</p>
                <details class="tune"><summary>怎么检查代理和出口？</summary>
                  <p>先在 VPS 运行 <code>edge doctor</code>（Docker 容器内）或 <code>sudo edge-stack doctor</code>（原生）。检查进程、监听归属和证书，不发公网请求。</p>
                  <p>需要实测时用 <code>--egress</code> 检查 VPS 的出口，或从设备的导入页取得 <code>--device</code> 命令来验证该节点。最后还须从实际客户端验证公网可达性。</p>
                </details>
                <div class="actions"><a class="button" href="{self.prefix}inbounds#new">新建入站</a>
                <a class="button secondary" href="{self.prefix}devices">添加设备</a>
                <a href="/">查看原有节点与订阅</a></div></section>''')
        elif path == "/inbounds":
            try:
                occupied = listeners()
            except Error:
                occupied = None
            rows = []

            def local_status(kind, port):
                if occupied is None:
                    return badge("应监听 · 未核对", "wait")
                if store.sockets(kind, port) <= occupied:
                    return badge("本机端口已占用", "listen")
                return badge("预期端口未监听", "paused")
            for item in inbounds:
                ident = item["id"]
                kind = store.protocol(item)
                if kind not in templates:
                    status, action = badge("未在部署中启用", "off"), "—"
                elif ident == store.DEFAULT_INBOUND:
                    status, action = local_status(kind, item["port"]), f'<a class="button secondary" href="{self.prefix}devices?inbound={ident}#add-device">添加设备</a>'
                else:
                    permitted = store.permitted_devices(state, ident, revoked)
                    status = badge("暂停", "paused") if not item["enabled"] else local_status(kind, item["port"]) if permitted else badge("等待添加设备", "wait")
                    action = self.form("toggle", number, hidden("inbound", ident),
                                       "暂停" if item["enabled"] else "启用", secondary=True)
                    if item["enabled"]:
                        action += f'<a class="button secondary" href="{self.prefix}devices?inbound={ident}#add-device">添加设备</a>'
                rows.append((escape(item["name"]), store.PROTOCOLS[kind][0],
                             f'<span class="mono">{item["port"]}/{store.socket_label(kind)}</span>', status,
                             f'<div class="actions">{action}</div>'))
            saved = table(("名称", "协议", "端口", "状态", "操作"), rows)
            suggested = presets.recommendations(runtime, state, occupied) if occupied is not None else {}
            options = "".join(f'<option value="{kind}" data-port="{suggested.get(kind, ("",))[0] or ""}" '
                              f'data-details="{escape(presets.details(kind, runtime))}"'
                              f'{" data-path" if kind in store.PATH_PROTOCOLS else ""}>{store.PROTOCOLS[kind][0]}</option>'
                              for kind in templates)
            first = templates[0]
            port = suggested.get(first, ("",))[0] or ""
            form = self.form("inbound", number, f'''
                <div class="wizard" data-wizard>
                  <div class="fields"><label>协议<select name="protocol">{options}</select></label>
                    <label>节点名称<input name="name" required maxlength="48" value="{store.PROTOCOLS[first][0]}"></label>
                    <label>端口<input name="port" type="number" inputmode="numeric" min="1" max="65535" value="{port}" required></label>
                    <label>首台设备<input name="first_device" maxlength="48" value="我的设备" placeholder="留空仅创建入站"></label>
                  </div>
                  <div class="template-banner"><span class="eyebrow">本机推荐 · {presets.REVISION}</span>
                    <p data-template-details aria-live="polite">{escape(presets.details(first, runtime))}</p></div>
                  <details class="tune"><summary>高级参数</summary>
                    <label>WS / XHTTP 路径（留空自动生成）<input name="path" maxlength="96" placeholder="/path" autocapitalize="none" spellcheck="false"></label>
                    <p class="muted">证书、REALITY 目标等继承部署设置；每台设备的凭据自动生成。</p>
                  </details>
                  <p class="muted">推荐根据已启用内核、本机端口和已保存配置得出；不会自动获取第三方目标，也不承诺线路不被封。</p>
                </div>''', "预览并创建节点")
            firewall = self.manager.firewall_status()
            self.page("入站", "inbounds", f'''
                <div class="jump-links"><a href="#saved-inbounds">已保存的入站</a><a href="#protocols">全部 {len(store.PROTOCOLS)} 种协议</a></div>
                <section class="box wizard-panel" id="new"><span class="eyebrow">节点向导</span><h2>新建节点</h2>
                <p class="subtitle">推荐参数已填好。保留首台设备，即可在确认后直接导入。</p>
                {form}<p class="muted">{escape(firewall)}</p></section>
                <section class="box list-section" id="saved-inbounds"><h2>已保存的入站</h2>{saved}
                <p class="muted">本机端口被占用不代表它属于 EdgeStack，也不证明能认证、转发或从公网访问。用 <code>edge doctor</code> 核对进程归属。</p></section>
                {catalog(templates)}''')
        elif path == "/devices":
            inbound_map = {item["id"]: item for item in inbounds}
            rows = []
            for item in devices:
                inbound = inbound_map[item["inbound"]]
                available = store.inbound_active(runtime, inbound)
                can_export = item["active"] and available
                status = badge("已撤销", "revoked") if not item["active"] else badge("入站未启用", "off") if not available else badge("可导入", "ok")
                export = f'<a class="button secondary" href="{self.prefix}devices/{item["id"]}">导入</a>' if can_export else ""
                revoke = self.form("revoke", number, hidden("device", item["id"]), "撤销", danger=True) if item["active"] else ""
                rows.append((escape(item["name"]), escape(inbound["name"]), status,
                             f'<div class="actions">{export}{revoke}</div>' if export or revoke else "—"))
            saved = table(("设备", "入站", "状态", "操作"), rows, "还没有托管设备。")
            selected = parse_qs(urlsplit(self.path).query).get("inbound", [""])[0]
            choices = "".join(f'<option value="{i["id"]}"{" selected" if i["id"] == selected else ""}>'
                              f'{escape(i["name"])} · {store.PROTOCOLS[store.protocol(i)][0]} · {i["port"]}</option>'
                              for i in inbounds if store.inbound_active(runtime, i))
            form = self.form("device", number, '<div class="fields"><label>设备名称'
                             '<input name="name" required maxlength="48" placeholder="例如：我的手机"></label>'
                             f'<label>关联入站<select name="inbound" required>{choices}</select></label></div>',
                             "预览新设备") if choices else f'<a href="{self.prefix}inbounds#new">先新建一个入站</a>'
            self.page("设备", "devices", f'''
                <p class="subtitle">为每台设备生成独立凭据，随时撤销。旧节点不会列在这里。</p>
                <div class="jump-links"><a href="#add-device">添加设备</a></div>
                <section class="box list-section"><h2>已添加的设备</h2>{saved}</section>
                <section class="box" id="add-device"><h2>添加设备</h2>{form}</section>''')
        elif path == "/domain":
            bound = runtime.get("domain", "")
            manage_url = escape(runtime["panel_url"] + self.prefix.lstrip("/"))
            verb = "更换域名" if bound else "绑定域名"
            access_note = {"private": "后台只监听回环，请使用 SSH 隧道。",
                           "direct": "后台仅向允许的管理 IP 开放；无域名时仅在可信网络使用 HTTP。",
                           "public": "请验证后台的 TLS 证书后再输入密码。"}[runtime["panel_access"]]
            acme_note = (" 域名证书签发和续期需要公网 TCP 80。" if runtime["acme_enabled"] else "")
            if bound and runtime["panel_access"] != "private" and runtime["panel_port"] != 443:
                access_note += " 域名免填写端口需使用 HTTPS 443；当前端口保留，避免影响现有节点。"
            status = f'''<section class="box"><h2>当前配置</h2><dl>
                <dt>域名</dt><dd class="mono">{escape(bound) or "未绑定"}</dd>
                <dt>后台地址</dt><dd class="mono">{manage_url}</dd>
                <dt>节点地址</dt><dd class="mono">{escape(runtime["node_host"])}</dd></dl>
                <p class="muted">{access_note}{acme_note}</p></section>'''
            path_form = f'''<section class="box"><h2>管理后台后缀</h2>
                <p class="muted">默认 <code>mytw</code>。修改后立即使用新网址；不用重启，不改节点、端口、账号或登录状态。后缀不能代替密码或来源限制。</p>
                <form action="{self.prefix}panel-path" method="post">{hidden("token", self.csrf("panel-path"))}
                  <div class="fields"><label>网址后缀<input name="suffix" required maxlength="48" value="{self.prefix.strip('/')}"
                    placeholder="mytw" autocapitalize="none" spellcheck="false"></label></div>
                  <button type="submit">保存并打开新入口</button>
                </form></section>'''
            form = f'''<section class="box"><h2>{verb}</h2>
                <p class="muted">先把域名的 A 记录指向本机 IP <span class="mono">{escape(runtime["public_ip"])}</span>。绑定后请重新导入使用新地址的节点配置。</p>
                <form action="{self.prefix}domain" method="post">{hidden("token", self.csrf("domain"))}<div class="fields">
                <label>域名<input name="domain" required maxlength="253" placeholder="proxy.example.com"
                inputmode="url" autocapitalize="none" spellcheck="false"></label></div>
                <button type="submit">预览绑定</button></form></section>'''
            self.page("后台设置", "domain", status + path_form + form)
        else:
            rows = []
            for item in history:
                rollback = self.form("rollback", number, hidden("target", item["id"]), "预览回滚", secondary=True) if item["id"] != number else "当前"
                rows.append((f'<span class="mono">#{item["id"]}</span>', short_date(item["created"]),
                             escape(item["action"]), rollback))
            if number:
                rollback = self.form("rollback", number, hidden("target", 0), "预览回滚", secondary=True)
                rows.append(('<span class="mono">#0</span>', "—", "未添加托管配置", rollback))
            saved = table(("版本", "时间", "变更", "操作"), rows, "还没有托管变更。")
            self.page("版本历史", "history", f'''
                <p class="subtitle">最近的成功应用。回滚不会恢复已撤销的凭据，也不修改已有订阅。</p>
                <section class="box list-section">{saved}</section>''')

    def device_export(self, ident: str, kind: str | None):
        inbound, device = self.manager.export(ident)
        runtime = self.manager.runtime
        if kind == "qr":
            uri = exports.node_uri(runtime, inbound, device)
            result = subprocess.run(["qrencode", "-o", "-", "-s", "6", "-m", "4"], input=uri.encode(),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            if result.returncode:
                raise Error("未能生成二维码，请先复制节点链接。", 503)
            return self.send(200, result.stdout, "image/png")
        if kind:
            data = exports.export_data(runtime, inbound, device, kind)
            return self.send(200, data, "text/plain; charset=utf-8", exports.FORMATS[kind][0])
        url = f"{self.prefix}devices/{ident}"
        protocol = store.protocol(inbound)
        help_text = {
            "vless": "请使用支持当前 REALITY / Vision 的客户端。",
            "ss2022": "客户端须支持 SS2022 多用户密钥。",
            "ss-aead": "这是传统 Shadowsocks AEAD，一个监听端口对应一个设备。",
            "hysteria2": "扫码客户端须校验证书固定值。Hysteria 官方配置与证书需下载到同一目录；Mihomo 可直接用 Provider。",
            "vless-xhttp": "需要支持 XHTTP stream-up 的 Xray 或 Mihomo。自签证书请下载带固定值的配置。",
            "anytls": "自签证书请用带固定值的 sing-box 1.13+ 或 Mihomo 配置。",
            "tuic": "需要支持 TUIC v5 的客户端。自签证书请用带固定值的 sing-box 1.13+ 或 Mihomo 配置。",
        }.get(protocol, "自签证书请用带校验的 Xray、Mihomo 或 sing-box 1.14 配置。Orbit 优先导入 sing-box JSON；不要关闭验证。公开受信证书可导出链接和二维码。")
        choices = exports.available(runtime, inbound)
        sharing = ""
        if "link" in choices:
            uri = exports.node_uri(runtime, inbound, device)
            sharing = f'''
                <section class="box export"><div><h2>链接或二维码</h2>
                <label>节点链接<textarea id="node-link" readonly rows="4">{escape(uri)}</textarea></label>
                <div class="actions"><button type="button" data-copy="node-link">复制节点链接</button>
                <a class="button secondary" href="{url}/link">下载链接</a></div></div>
                <figure class="qr"><img src="{url}/qr" width="216" height="216" loading="lazy" alt="此设备的私有节点二维码"></figure></section>'''
        downloads = "".join(f'<li><a class="download" href="{url}/{fmt}">{DOWNLOAD_ICON}'
                            f'<span>{exports.FORMATS[fmt][1]}</span></a></li>'
                            for fmt in choices if fmt != "link")
        self.page("导入设备", "devices", f'''
            <p class="subtitle">{escape(device['name'])} · {escape(inbound['name'])} · {store.PROTOCOLS[protocol][0]}</p>
            <p class="muted">{help_text}</p>{sharing}
            <section class="box"><h2>下载客户端配置</h2><ul class="downloads">{downloads}</ul>
            <p class="muted">除公共证书外，这些文件包含设备凭据。托管设备不会加入旧公开订阅。</p></section>
            <section class="box"><h2>验证此设备</h2>
            <p>在 VPS 上手动运行 <code>edge doctor --device {ident}</code>（Docker 容器内），原生安装用 <code>sudo edge-stack doctor --device {ident}</code>。</p>
            <p class="muted">仅该命令会启动短时回环客户端，访问固定的 HTTPS IP 回显以验证转发；不重启服务，也不是从客户端网络测公网连通性。</p></section>''')

    def fields(self) -> dict[str, str]:
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            raise Error("不支持此表单类型。", 415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8192:
                raise Error("表单大小不受支持。", 413)
            values = parse_qs(self.rfile.read(size).decode(), keep_blank_values=True, max_num_fields=10)
            return {key: items[0] for key, items in values.items()}
        except (ValueError, TimeoutError) as exc:
            raise Error("无法读取表单。") from exc

    def do_POST(self):
        self.prefix = edge.panel_prefix(self.manager.data)
        path = urlsplit(self.path).path
        try:
            if not path.startswith(self.prefix):
                return self.send(404, "Not found", "text/plain")
            if path in (self.prefix + "setup", self.prefix + "login"):
                return self.account_submit(path)
            if not self.logged_in():
                return self.redirect(self.prefix)
            if path == self.prefix + "logout":
                if not self.matches(self.csrf("logout"), self.fields().get("token", "")):
                    raise Error("退出请求已过期。", 403)
                self.server.auth.logout(self.session)
                return self.redirect(self.prefix + "login", "")
            path = path[len(self.prefix) - 1:]
            if path == "/panel-path":
                return self.save_panel_path()
            if path == "/domain":
                return self.domain_preview()
            if path == "/domain-apply":
                return self.domain_apply()
            if path not in ("/preview", "/apply"):
                raise Error("没有这个操作。", 404)
            form = self.fields()
            operation = form.get("operation", "")
            revision = form.get("revision", "")
            if operation not in FIELDS or not re.fullmatch(r"[0-9]{1,16}", revision):
                raise Error("操作或版本无效。")
            revision = int(revision)
            values = {key: form.get(key, "") for key in FIELDS[operation]}
            check = self.csrf("preview" if path == "/preview" else operation, revision,
                              {} if path == "/preview" else values)
            token = form.get("token", "")
            if not re.fullmatch(r"[0-9a-f]{64}", token) or not hmac.compare_digest(check, token):
                raise Error("表单已失效或未经预览。请重新打开页面。", 403)
            if path == "/preview":
                summary, impact = self.manager.preview(revision, operation, values)
                inputs = hidden("operation", operation) + hidden("revision", revision)
                inputs += hidden("token", self.csrf(operation, revision, values))
                inputs += "".join(hidden(key, value) for key, value in values.items())
                destination = self.destination(operation)
                return self.page("应用前确认", destination.removeprefix(self.prefix), f'''
                    <section class="box confirm"><h2>{escape(summary)}</h2>
                    <p>{escape(impact)}</p>
                    <div class="actions"><form action="{self.prefix}apply" method="post">{inputs}
                    <button type="submit">确认应用</button></form><a href="{destination}">取消</a></div></section>''')
            device = self.manager.apply(revision, operation, values)
            return self.redirect(f"{self.prefix}devices/{device}" if device else self.destination(operation))
        except Error as exc:
            self.error_page(exc)

    def destination(self, operation: str) -> str:
        page = "inbounds" if operation in ("inbound", "toggle") else "history" if operation == "rollback" else "devices"
        return self.prefix + page

    def save_panel_path(self):
        form = self.fields()
        if not self.matches(self.csrf("panel-path"), form.get("token", "")):
            raise Error("表单已失效。", 403)
        try:
            slug = edge.validate_panel_path(form.get("suffix", ""))
        except edge.ConfigError as exc:
            raise Error(str(exc)) from exc
        try:
            edge.atomic_write(self.manager.data / edge.PANEL_PATH_FILE, slug + "\n", 0o600)
        except OSError as exc:
            raise Error("无法保存后缀，后台地址没有更改。", 503) from exc
        return self.redirect(f"/{slug}/domain")

    def domain_preview(self):
        form = self.fields()
        if not self.matches(self.csrf("domain"), form.get("token", "")):
            raise Error("表单已失效。", 403)
        domain = form.get("domain", "").strip().rstrip(".").lower()
        if not edge.valid_domain(domain):
            raise Error("域名格式不正确，请输入形如 proxy.example.com 的域名。")
        ip = edge.detect_public_ip("")
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo(domain, None, socket.AF_INET, socket.SOCK_STREAM)}
        except OSError:
            raise Error(f"{domain} 还没有解析出 A 记录。请先在域名服务商把 A 记录指向本机 IP {ip}，等解析生效后再试。") from None
        if ip not in addresses:
            found = ", ".join(sorted(addresses))
            raise Error(f"{domain} 目前解析到 {found}，不是本机 IP {ip}。请先把 A 记录指向本机 IP，等解析生效后再试。")
        token = self.csrf("bind-domain", fields={"domain": domain})
        runtime = self.manager.runtime
        panel = runtime["panel_url"] if runtime["panel_access"] == "private" else edge.make_url("https", domain, runtime["panel_port"])
        return self.page("绑定前确认", "domain", f'''
            <section class="box confirm"><h2>把节点地址切换到 {escape(domain)}</h2>
            <p>已确认域名解析到本机 IP <span class="mono">{escape(ip)}</span>。后台访问模式不变，绑定后的管理入口：
            <span class="mono">{escape(panel + self.prefix.lstrip('/'))}</span>。</p>
            <div class="actions"><form action="{self.prefix}domain-apply" method="post">
            {hidden("domain", domain)}{hidden("token", token)}
            <button type="submit">确认绑定</button></form><a href="{self.prefix}domain">取消</a></div></section>''')

    def domain_apply(self):
        form = self.fields()
        domain = form.get("domain", "").strip().rstrip(".").lower()
        token = form.get("token", "")
        check = self.csrf("bind-domain", fields={"domain": domain})
        if not re.fullmatch(r"[0-9a-f]{64}", token) or not hmac.compare_digest(check, token):
            raise Error("确认信息已失效，请重新提交域名。", 403)
        daemons = self.manager.bind_domain(domain)
        panel = self.manager.runtime["panel_url"]
        self.page("域名已绑定", "", f'''
            <section class="box confirm"><h2>{escape(domain)} 已绑定</h2>
            <p>节点配置已更新。服务切换后的管理入口：<span class="mono">{escape(panel + self.prefix.lstrip('/'))}</span>。</p>
            <div class="actions"><a href="{self.prefix}">返回概览</a></div></section>''')
        self.manager.schedule_restart(daemons)


def main():
    os.umask(0o077)
    manager = Manager(edge.DATA)
    SOCKET.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    SOCKET.unlink(missing_ok=True)
    with Console(manager) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
