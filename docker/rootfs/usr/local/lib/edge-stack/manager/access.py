"""Web-facing account forms; the console never forwards browser auth to a daemon."""
from __future__ import annotations

import hmac
import time
from html import escape
from http.cookies import SimpleCookie, CookieError

from manager import store
from manager.auth import TTL, TOKEN, USER, valid_password


class Access:
    prefix: str
    session = ""

    def csrf(self, action: str, revision: int = 0, fields: dict | None = None) -> str:
        return store.preview_token(self.server.secret, f"{self.session}:{action}", revision, fields or {})

    @staticmethod
    def matches(expected: str, value: str) -> bool:
        return bool(TOKEN.fullmatch(value) and hmac.compare_digest(expected, value))

    def logged_in(self) -> bool:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", "")).get("edge_session")
        except CookieError:
            return False
        if cookie and TOKEN.fullmatch(cookie.value) and self.server.auth.active(cookie.value):
            self.session = cookie.value
            return True
        return False

    def redirect(self, location: str, token: str | None = None):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        if token is not None:
            secure = "; Secure" if self.headers.get("X-Edge-HTTPS") == "1" else ""
            age = TTL if token else 0
            self.send_header("Set-Cookie", f"edge_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={age}{secure}")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def account_page(self, setup: bool, message: str = "", status: int = 200):
        action = "setup" if setup else "login"
        title = "设置管理员账号" if setup else "登录控制台"
        code = ('<label>一次性认领码<input name="code" required maxlength="32" autocomplete="off" autocapitalize="none" spellcheck="false"></label>'
                '<p class="muted">请用 VPS 上的 credentials 命令领取认领码。不要把认领码分享给别人。</p>' if setup else "")
        password = ('<label>密码<input type="password" name="password" required autocomplete="{}" '
                    'autocapitalize="none" spellcheck="false" data-password></label>').format(
            "new-password" if setup else "current-password")
        confirmation = ('<label>确认密码<input type="password" name="confirm" required autocomplete="new-password" '
                        'autocapitalize="none" spellcheck="false" data-password></label>' if setup else "")
        notice = f'<p class="notice" role="alert">{escape(message)}</p>' if message else ""
        self.page(title, "", f'''<section class="box access-card">
            <div class="access-mark" aria-hidden="true">E</div>
            <p class="eyebrow">{"初次使用" if setup else "七天会话"}</p><h2>{title}</h2>{notice}
            <form action="{self.prefix}{action}" method="post" class="access-form">
              <input type="hidden" name="token" value="{self.csrf(action)}">{code}
              <label>账号<input name="username" maxlength="64" required autocomplete="username" autocapitalize="none" spellcheck="false"></label>
              {password}{confirmation}<label class="check"><input data-show-passwords type="checkbox"> 显示密码</label>
              <button type="submit">{"设置并进入后台" if setup else "登录"}</button>
            </form><p class="muted">此浏览器登录状态保留 7 天，主动退出会立即失效。</p></section>''', status, guest=True)

    def account_submit(self, path: str):
        setup = path == self.prefix + "setup"
        _, claim = self.server.auth.identity()
        if setup != bool(claim):
            return self.redirect(self.prefix + ("setup" if claim else "login"))
        form = self.fields()
        if not self.matches(self.csrf("setup" if setup else "login"), form.get("token", "")):
            return self.account_page(setup, "页面已过期，请重试。", 403)
        now = time.monotonic()
        self.server.login_attempts = attempts = {k: v for k, v in self.server.login_attempts.items() if v[0] > now}
        peer = self.headers.get("X-Edge-Client", "local")
        deadline, failures = attempts.get(peer, (now + 60, 0))
        if failures >= 8 or (len(attempts) >= 512 and peer not in attempts):
            return self.account_page(setup, "尝试次数过多，请稍后再试。", 429)
        user, password = form.get("username", "").strip(), form.get("password", "")
        if setup and (not USER.fullmatch(user) or not valid_password(password) or password != form.get("confirm")):
            return self.account_page(True, "账号支持字母、数字和 . _ @ -；请填写两次相同的非空密码（最多 256 字节）。", 400)
        result = self.server.auth.claim(form.get("code", "").strip(), user, password) if setup else self.server.auth.login(user, password)
        if not result:
            attempts[peer] = (deadline, failures + 1)
            return self.account_page(setup, "认领码错误或已用过。" if setup else "账号或密码错误。", 401)
        attempts.pop(peer, None)
        return self.redirect(self.prefix, result)
