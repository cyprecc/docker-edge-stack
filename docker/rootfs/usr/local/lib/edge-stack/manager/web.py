"""Small server-rendered console. Caddy authenticates over a private Unix socket."""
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
from manager import exports, store
from manager.service import FIELDS, Manager
from manager.store import Error

PREFIX = "/manage/"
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


def empty_row(columns: int, message: str) -> str:
    return f'<tr><td colspan="{columns}" class="muted">{message}</td></tr>'


def table(headings: tuple[str, ...], rows: str) -> str:
    head = "".join(f"<th scope=\"col\">{heading}</th>" for heading in headings)
    return f'<div class="table-scroll"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'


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
        self.secret = secrets.token_bytes(32)
        self.template = (WEB_ROOT / "layout.html").read_text(encoding="utf-8")
        self.assets = {
            "/console.css": ("text/css; charset=utf-8", (WEB_ROOT / "console.css").read_bytes()),
            "/console.js": ("text/javascript; charset=utf-8", (WEB_ROOT / "console.js").read_bytes()),
        }
        super().__init__(str(SOCKET), Handler)


class Handler(BaseHTTPRequestHandler):
    server: Console

    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, _format, *args):
        # User labels, URLs and request bodies may contain credentials.
        pass

    def send(self, status, body, content_type="text/html; charset=utf-8", filename=None):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def page(self, title: str, section: str, body: str, status: int = 200):
        nav = "".join(
            f'<a href="{PREFIX}{url}"{aria}>{NAV_ICONS[url]}<span>{name}</span></a>'
            for name, url in (("概览", ""), ("入站", "inbounds"), ("设备", "devices"), ("域名", "domain"), ("版本", "history"))
            for aria in (' aria-current="page"' if url == section else "",)
        )
        content = self.server.template.replace("{{TITLE}}", title).replace("{{NAV}}", nav).replace("{{BODY}}", body)
        self.send(status, content)

    def error_page(self, exc: Error):
        self.page("操作未完成", "", f'<p class="notice">{escape(str(exc))}</p>'
                  f'<p><a class="button" href="{PREFIX}">返回管理后台</a></p>', exc.status)

    @property
    def manager(self) -> Manager:
        return self.server.manager

    def form(self, operation: str, revision: int, controls: str, button: str, *,
             secondary=False, danger=False) -> str:
        token = store.preview_token(self.server.secret, "preview", revision, {})
        style = " danger" if danger else " secondary" if secondary else ""
        css = f' class="{style.strip()}"' if style else ""
        return (f'<form action="{PREFIX}preview" method="post">' + hidden("operation", operation)
                + hidden("revision", revision) + hidden("token", token) + controls
                + f'<button{css} type="submit">{button}</button></form>')

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path in self.server.assets:
                content_type, body = self.server.assets[path]
                return self.send(200, body, content_type)
            match = re.fullmatch(r"/devices/([a-f0-9]{32})(?:/([a-z0-9]+))?", path)
            if match:
                return self.device_export(*match.groups())
            if path in ("/", "/inbounds", "/devices", "/domain", "/history"):
                return self.screen(path)
            raise Error("没有这个页面。", 404)
        except Error as exc:
            self.error_page(exc)

    do_HEAD = do_GET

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
            manage_url = f'{escape(runtime["panel_url"])}manage/'
            if runtime["panel_access"] == "public":
                access_label = "域名直连" if runtime.get("domain") else "IP 直连"
            else:
                access_label = {"private": "SSH 隧道", "legacy": "公网直达"}[runtime["panel_access"]]
            bound = runtime.get("domain", "")
            domain_cell = escape(bound) if bound else f'<a href="{PREFIX}domain">未绑定，去绑定</a>'
            protocols = "".join(f'<span class="chip">{store.PROTOCOLS[kind][0]}</span>' for kind in templates)
            self.page("概览", "", f'''
                <p class="subtitle">管理入站、独立设备凭据和客户端导入配置。</p>
                <div class="stats">
                  <section><span>已启用入站</span><strong data-count="{enabled}">{enabled}</strong></section>
                  <section><span>未撤销设备</span><strong data-count="{count}">{count}</strong></section>
                  <section><span>当前配置版本</span><strong>#{number}</strong></section>
                </div>
                <section class="box"><h2>当前部署</h2><dl><dt>节点地址</dt><dd class="mono">{host}</dd>
                <dt>域名</dt><dd class="mono">{domain_cell}</dd>
                <dt>后台访问</dt><dd>{access_label} · <span class="mono">{manage_url}</span></dd>
                <dt>已启用协议</dt><dd>{protocols}</dd></dl>
                <p class="muted">这里展示本机配置，不代表客户端线路实测结果。</p>
                <div class="actions"><a class="button" href="{PREFIX}inbounds#new">新建入站</a>
                <a class="button secondary" href="{PREFIX}devices">添加设备</a>
                <a href="/">查看原有节点与订阅</a></div></section>''')
        elif path == "/inbounds":
            rows = []
            for item in inbounds:
                ident = item["id"]
                kind = store.protocol(item)
                if kind not in templates:
                    status, action = badge("未在部署中启用", "off"), "—"
                elif ident == store.DEFAULT_INBOUND:
                    status, action = badge("启用", "ok"), f'<a href="{PREFIX}devices?inbound={ident}">添加设备</a>'
                else:
                    listeners = store.permitted_devices(state, ident, revoked)
                    status = badge("暂停", "paused") if not item["enabled"] else badge("监听", "listen") if listeners else badge("等待添加设备", "wait")
                    action = self.form("toggle", number, hidden("inbound", ident),
                                       "暂停" if item["enabled"] else "启用", secondary=True)
                    if item["enabled"]:
                        action += f'<a href="{PREFIX}devices?inbound={ident}">添加设备</a>'
                rows.append(f'<tr><td>{escape(item["name"])}</td><td>{store.PROTOCOLS[kind][0]}</td>'
                            f'<td class="mono">{item["port"]}/{store.socket_label(kind)}</td><td>{status}</td>'
                            f'<td><div class="actions">{action}</div></td></tr>')
            saved = table(("名称", "协议", "端口", "状态", "操作"), "".join(rows))
            options = "".join(f'<option value="{kind}">{store.PROTOCOLS[kind][0]} / {store.socket_label(kind)}</option>'
                              for kind in templates)
            form = self.form("inbound", number, f'''
                <div class="fields"><label>入站名称<input name="name" required maxlength="48" placeholder="例如：家庭设备"></label>
                <label>协议<select name="protocol">{options}</select></label>
                <label>端口<input name="port" type="number" min="1" max="65535" placeholder="例如：2443" required></label></div>''', "预览新入站")
            self.page("入站", "inbounds", f'''
                <p class="subtitle">旧节点和订阅保持原样。托管入站添加设备后才开始监听。</p>
                <section class="box">{saved}</section>
                <section class="box" id="new"><h2>新建入站</h2>
                <p class="muted">只列出已启用内核的协议。传统 Shadowsocks AEAD 每个入站只能有一个有效设备。</p>
                <p class="muted">后台不会自动修改防火墙或云安全组。</p>{form}</section>''')
        elif path == "/devices":
            inbound_map = {item["id"]: item for item in inbounds}
            rows = []
            for item in devices:
                inbound = inbound_map[item["inbound"]]
                available = store.inbound_active(runtime, inbound)
                can_export = item["active"] and available
                status = badge("已撤销", "revoked") if not item["active"] else badge("入站未启用", "off") if not available else badge("可用", "ok")
                export = f'<a href="{PREFIX}devices/{item["id"]}">导入</a>' if can_export else ""
                revoke = self.form("revoke", number, hidden("device", item["id"]), "撤销", danger=True) if item["active"] else ""
                rows.append(f'<tr><td>{escape(item["name"])}</td><td>{escape(inbound["name"])}</td>'
                            f'<td>{status}</td><td><div class="actions">{export}{revoke}</div></td></tr>')
            saved = table(("设备", "入站", "状态", "操作"), "".join(rows) or empty_row(4, "还没有托管设备。"))
            selected = parse_qs(urlsplit(self.path).query).get("inbound", [""])[0]
            choices = "".join(f'<option value="{i["id"]}"{" selected" if i["id"] == selected else ""}>'
                              f'{escape(i["name"])} · {store.PROTOCOLS[store.protocol(i)][0]} · {i["port"]}</option>'
                              for i in inbounds if store.inbound_active(runtime, i))
            form = self.form("device", number, '<div class="fields"><label>设备名称'
                             '<input name="name" required maxlength="48" placeholder="例如：我的手机"></label>'
                             f'<label>关联入站<select name="inbound" required>{choices}</select></label></div>',
                             "预览新设备") if choices else f'<a href="{PREFIX}inbounds#new">先新建一个入站</a>'
            self.page("设备", "devices", f'''
                <p class="subtitle">为每台设备生成独立凭据，随时撤销。旧节点不会列在这里。</p>
                <section class="box">{saved}</section><section class="box"><h2>添加设备</h2>{form}</section>''')
        elif path == "/domain":
            bound = runtime.get("domain", "")
            manage_url = f'{escape(runtime["panel_url"])}manage/'
            verb = "更换域名" if bound else "绑定域名"
            access_note = ("后台仍只监听回环，通过 SSH 隧道访问，不要放行后台端口。"
                           if runtime["panel_access"] == "private" else
                           "公网后台建议仅允许运维 IP 访问；请验证证书后再输入密码。")
            acme_note = (" 域名证书签发和续期需要公网 TCP 80。"
                         if runtime["panel_access"] == "public" or runtime["subscription_port"] else "")
            status = f'''<section class="box"><h2>当前配置</h2><dl>
                <dt>域名</dt><dd class="mono">{escape(bound) or "未绑定"}</dd>
                <dt>后台地址</dt><dd class="mono">{manage_url}</dd>
                <dt>节点地址</dt><dd class="mono">{escape(runtime["node_host"])}</dd></dl>
                <p class="muted">{access_note}{acme_note}</p></section>'''
            form = f'''<section class="box"><h2>{verb}</h2>
                <p class="muted">先把域名的 A 记录指向本机 IP <span class="mono">{escape(runtime["public_ip"])}</span>。绑定后请重新导入使用新地址的节点配置。</p>
                <form action="{PREFIX}domain" method="post"><div class="fields">
                <label>域名<input name="domain" required maxlength="253" placeholder="proxy.example.com"></label></div>
                <button type="submit">预览绑定</button></form></section>'''
            self.page("域名", "domain", status + form)
        else:
            rows = []
            for item in history:
                rollback = self.form("rollback", number, hidden("target", item["id"]), "预览回滚", secondary=True) if item["id"] != number else "当前"
                rows.append(f'<tr><td class="mono">#{item["id"]}</td><td>{short_date(item["created"])}</td>'
                            f'<td>{escape(item["action"])}</td><td>{rollback}</td></tr>')
            if number:
                rollback = self.form("rollback", number, hidden("target", 0), "预览回滚", secondary=True)
                rows.append(f'<tr><td class="mono">#0</td><td>—</td><td>未添加托管配置</td><td>{rollback}</td></tr>')
            saved = table(("版本", "时间", "变更", "操作"), "".join(rows) or empty_row(4, "还没有托管变更。"))
            self.page("版本历史", "history", f'''
                <p class="subtitle">最近的成功应用。回滚不会恢复已撤销的凭据，也不修改已有订阅。</p>
                <section class="box">{saved}</section>''')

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
        url = f"{PREFIX}devices/{ident}"
        protocol = store.protocol(inbound)
        help_text = {
            "vless": "请使用支持当前 REALITY / Vision 的客户端。",
            "ss2022": "客户端须支持 SS2022 多用户密钥。",
            "ss-aead": "这是传统 Shadowsocks AEAD，一个监听端口对应一个设备。",
            "hysteria2": "扫码客户端须校验证书固定值。Hysteria 官方配置与证书需下载到同一目录；Mihomo 可直接用 Provider。",
        }.get(protocol, "自签证书只提供带固定值的配置。使用匹配节点地址的公开受信证书后，可导出链接和二维码。")
        choices = exports.available(runtime, inbound)
        sharing = ""
        if "link" in choices:
            uri = exports.node_uri(runtime, inbound, device)
            sharing = f'''
                <section class="box export"><div><h2>链接或二维码</h2>
                <label>节点链接<textarea id="node-link" readonly rows="4">{escape(uri)}</textarea></label>
                <div class="actions"><button type="button" data-copy="node-link">复制节点链接</button>
                <a href="{url}/link">下载链接</a></div><p id="copy-result" aria-live="polite" class="muted"></p></div>
                <figure class="qr"><img src="{url}/qr" width="216" height="216" alt="此设备的私有节点二维码"></figure></section>'''
        downloads = "".join(f'<li><a class="download" href="{url}/{fmt}">{DOWNLOAD_ICON}'
                            f'<span>{exports.FORMATS[fmt][1]}</span></a></li>'
                            for fmt in choices if fmt != "link")
        self.page("导入设备", "devices", f'''
            <p class="subtitle">{escape(device['name'])} · {escape(inbound['name'])} · {store.PROTOCOLS[protocol][0]}</p>
            <p class="muted">{help_text}</p>{sharing}
            <section class="box"><h2>下载客户端配置</h2><ul class="downloads">{downloads}</ul>
            <p class="muted">这些文件包含设备凭据。托管设备不会加入旧公开订阅。</p></section>''')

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
        path = urlsplit(self.path).path
        try:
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
            check = store.preview_token(self.server.secret, "preview" if path == "/preview" else operation,
                                        revision, {} if path == "/preview" else values)
            token = form.get("token", "")
            if not re.fullmatch(r"[0-9a-f]{64}", token) or not hmac.compare_digest(check, token):
                raise Error("表单已失效或未经预览。请重新打开页面。", 403)
            if path == "/preview":
                summary, impact = self.manager.preview(revision, operation, values)
                inputs = hidden("operation", operation) + hidden("revision", revision)
                inputs += hidden("token", store.preview_token(self.server.secret, operation, revision, values))
                inputs += "".join(hidden(key, value) for key, value in values.items())
                destination = self.destination(operation)
                return self.page("应用前确认", "", f'''
                    <section class="box confirm"><h2>{escape(summary)}</h2>
                    <p>{escape(impact)}</p>
                    <div class="actions"><form action="{PREFIX}apply" method="post">{inputs}
                    <button type="submit">确认应用</button></form><a href="{destination}">取消</a></div></section>''')
            self.manager.apply(revision, operation, values)
            self.send_response(303)
            self.send_header("Location", self.destination(operation))
            self.send_header("Content-Length", "0")
            self.end_headers()
        except Error as exc:
            self.error_page(exc)

    @staticmethod
    def destination(operation: str) -> str:
        page = "inbounds" if operation in ("inbound", "toggle") else "history" if operation == "rollback" else "devices"
        return PREFIX + page

    def domain_preview(self):
        form = self.fields()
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
        token = store.preview_token(self.server.secret, "bind-domain", 0, {"domain": domain})
        runtime = self.manager.runtime
        panel = runtime["panel_url"] if runtime["panel_access"] == "private" else edge.make_url("https", domain, runtime["panel_port"])
        return self.page("绑定前确认", "", f'''
            <section class="box confirm"><h2>把节点地址切换到 {escape(domain)}</h2>
            <p>已确认域名解析到本机 IP <span class="mono">{escape(ip)}</span>。后台访问模式不变，绑定后的管理入口：
            <span class="mono">{escape(panel)}manage/</span>。</p>
            <div class="actions"><form action="{PREFIX}domain-apply" method="post">
            {hidden("domain", domain)}{hidden("token", token)}
            <button type="submit">确认绑定</button></form><a href="{PREFIX}domain">取消</a></div></section>''')

    def domain_apply(self):
        form = self.fields()
        domain = form.get("domain", "").strip().rstrip(".").lower()
        token = form.get("token", "")
        check = store.preview_token(self.server.secret, "bind-domain", 0, {"domain": domain})
        if not re.fullmatch(r"[0-9a-f]{64}", token) or not hmac.compare_digest(check, token):
            raise Error("确认信息已失效，请重新提交域名。", 403)
        daemons = self.manager.bind_domain(domain)
        panel = self.manager.runtime["panel_url"]
        self.page("域名已绑定", "", f'''
            <section class="box confirm"><h2>{escape(domain)} 已绑定</h2>
            <p>节点配置已更新。服务切换后的管理入口：<span class="mono">{escape(panel)}manage/</span>。</p>
            <div class="actions"><a href="{PREFIX}">返回概览</a></div></section>''')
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
