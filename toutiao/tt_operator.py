#!/usr/bin/env python3
"""今日头条存稿 CLI（只存草稿，绝不正式发布）。

设计约束：
- 纯 Python 标准库，Windows Python 3.12 可跑。
- 没有 publish 子命令；唯一的写操作是 draft save，且 payload 固定 save=0。
  save 取值依据：xc-2000/toutiao-auto-publisher 的 build_payload 中
  mode="draft" 时 save=0、mode="publish" 时 save=1；wechatsync 头条适配器
  同样以 save:0 存草稿并返回 draftLink。AceDataCloud 脚本注释称 save=1
  为草稿，与前两者冲突，本实现采用 save=0=草稿。
- cookie 只存本机 TT_HOME/session.json，绝不打印到 stdout/stderr。
- 主动忽略环境代理：opener 挂 ProxyHandler({})，不读 HTTP(S)_PROXY。
- 无签名直发：不生成 _signature、不走 Chrome bridge。失败时按
  auth / challenge(签名或验证码) / param / network / server 分类报错，
  不静默重试。
"""

from __future__ import annotations

import argparse
import base64
import html as html_mod
import json
import mimetypes
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

MP = "https://mp.toutiao.com"
SSO = "https://sso.toutiao.com"
AID = 1231
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_IMG_BYTES = 12 * 1024 * 1024
CHALLENGE_CODES = {
    2222: "平台要求可信浏览器校验（疑似签名/风控拦截）",
    3001: "平台要求文本验证码",
    3002: "平台要求滑块验证码",
    3022: "该账号尚未完成创作者注册",
}


class TTError(RuntimeError):
    """kind: auth | challenge | param | network | server | local"""

    def __init__(self, kind: str, message: str, code=None):
        super().__init__(message)
        self.kind = kind
        self.code = code


def tt_home() -> Path:
    raw = os.environ.get("TT_HOME", "").strip()
    if raw:
        return Path(raw).expanduser()
    return Path(__file__).resolve().parent / "tt-home"


def out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


# ---------------------------------------------------------------- cookie jar

class CookieStore:
    """极简 cookie 存储：(name, domain) -> value。只收 toutiao.com 域。"""

    def __init__(self):
        self._jar: dict[tuple[str, str], str] = {}

    def set(self, name: str, value: str, domain: str = ".toutiao.com"):
        if name:
            self._jar[(name, domain.lower())] = value

    def get(self, name: str) -> str:
        for (n, _d), v in self._jar.items():
            if n == name:
                return v
        return ""

    def absorb_set_cookie(self, header_value: str):
        parts = [p.strip() for p in header_value.split(";")]
        if not parts or "=" not in parts[0]:
            return
        name, _, value = parts[0].partition("=")
        domain = ".toutiao.com"
        for attr in parts[1:]:
            if attr.lower().startswith("domain="):
                domain = attr.split("=", 1)[1].strip().lower()
        if "toutiao.com" not in domain:
            return
        if value:
            self.set(name.strip(), value.strip(), domain)
        else:
            self._jar.pop((name.strip(), domain), None)

    def header_for(self, url: str) -> str:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        pairs = []
        for (name, domain), value in self._jar.items():
            d = domain.lstrip(".")
            if host == d or host.endswith("." + d):
                pairs.append(f"{name}={value}")
        return "; ".join(pairs)

    def to_list(self) -> list:
        return [
            {"name": n, "value": v, "domain": d}
            for (n, d), v in sorted(self._jar.items())
        ]

    @classmethod
    def from_list(cls, items) -> "CookieStore":
        store = cls()
        for it in items or []:
            if isinstance(it, dict) and it.get("name"):
                store.set(str(it["name"]), str(it.get("value", "")),
                          str(it.get("domain") or ".toutiao.com"))
        return store

    def __bool__(self):
        return bool(self._jar)


# ---------------------------------------------------------------- HTTP layer

def _default_transport(method, url, headers, body, timeout=30):
    """返回 (status, [(header, value)...], text, final_url)。

    ProxyHandler({}) 明确禁用代理，不读环境变量里的 HTTP(S)_PROXY。
    不自动跟随重定向，由调用方决定（登录跳转要跟、API 跳登录页要报错）。
    """
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _NoRedirect(),
    )
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, list(resp.headers.items()), \
                raw.decode("utf-8", "replace"), resp.geturl()
    except urllib.error.HTTPError as e:
        raw = e.read()
        return e.code, list(e.headers.items()), \
            raw.decode("utf-8", "replace"), url
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TTError("network", f"网络请求失败：{type(e).__name__}: {e}") from e


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, cookies: CookieStore | None = None, transport=None):
        self.cookies = cookies or CookieStore()
        self.transport = transport or _default_transport
        self.article_ad_type = 3
        self.media_id = ""
        self.article_new_data = {}

    # -- low level ------------------------------------------------------
    def request(self, method, url, *, body=None, headers=None,
                referer=None, follow_redirects=False, timeout=30):
        hdrs = {
            "User-Agent": UA,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            "Referer": referer or f"{MP}/profile_v4/",
            "Origin": MP,
            "X-Requested-With": "XMLHttpRequest",
        }
        if headers:
            hdrs.update(headers)
        cookie = self.cookies.header_for(url)
        if cookie:
            hdrs["Cookie"] = cookie
        # CSRF：Ace 用 csrftoken->X-CSRFToken；xc 用 passport/tt 两个。
        for cname, hname in (("csrftoken", "X-CSRFToken"),
                             ("passport_csrf_token", "x-tt-passport-csrf-token"),
                             ("tt_csrf_token", "x-tt-csrf-token")):
            v = self.cookies.get(cname)
            if v:
                hdrs[hname] = v
        if isinstance(body, str):
            body = body.encode("utf-8")

        hops = 0
        while True:
            status, resp_headers, text, final_url = self.transport(
                method, url, hdrs, body, timeout)
            for k, v in resp_headers:
                if k.lower() == "set-cookie":
                    self.cookies.absorb_set_cookie(v)
            location = next((v for k, v in resp_headers
                             if k.lower() == "location"), "")
            if status in (301, 302, 303, 307, 308) and location:
                nxt = urllib.parse.urljoin(url, location)
                if follow_redirects and hops < 8:
                    url, method, body = nxt, "GET", None
                    cookie = self.cookies.header_for(url)
                    if cookie:
                        hdrs["Cookie"] = cookie
                    hops += 1
                    continue
                return status, text, nxt
            return status, text, final_url

    def api(self, method, path, *, body=None, headers=None, referer=None):
        """调 mp.toutiao.com 接口，返回 envelope dict；错误分类抛出。"""
        url = path if path.startswith("http") else MP + path
        status, text, final_url = self.request(
            method, url, body=body, headers=headers, referer=referer)
        if status in (301, 302, 303, 307, 308) or "/auth/page/login" in (
                final_url + text[:500]):
            raise TTError("auth", "登录态失效或未登录，请重新 auth login")
        if status in (401, 403):
            raise TTError("auth", f"接口返回 HTTP {status}，登录态可能失效")
        try:
            env = json.loads(text)
        except json.JSONDecodeError:
            raise TTError(
                "server",
                f"接口返回非 JSON（HTTP {status}）：{text[:200]}") from None
        if not isinstance(env, dict):
            raise TTError("server", f"接口响应格式异常（HTTP {status}）")
        code = env.get("code")
        if code is None:
            code = env.get("err_no")
        try:
            code = int(code) if code is not None else None
        except (TypeError, ValueError):
            code = None
        if code not in (None, 0):
            msg = str(env.get("message") or env.get("reason") or "")
            if code in CHALLENGE_CODES:
                raise TTError("challenge",
                              f"{CHALLENGE_CODES[code]}（code={code} {msg}）",
                              code=code)
            if "登录" in msg or "login" in msg.lower():
                raise TTError("auth", f"登录校验失败（code={code} {msg}）",
                              code=code)
            if code == 7115:
                raise TTError("param",
                              f"图片 uri 非法，整篇被拒（code=7115 {msg}）",
                              code=code)
            raise TTError("param", f"接口错误 code={code}：{msg}", code=code)
        if status >= 400:
            raise TTError("server", f"接口返回 HTTP {status}：{text[:200]}")
        return env

    # -- account --------------------------------------------------------
    def profile(self) -> dict:
        env = self.api("GET", "/mp/agw/media/user_login_status_api",
                       referer=f"{MP}/profile_v4/")
        data = env.get("data") if isinstance(env.get("data"), dict) else {}
        if not data.get("is_login"):
            raise TTError("auth", "登录态未生效或已失效，请重新 auth login")
        return data

    def account_name(self, data: dict) -> str:
        media = data.get("media") if isinstance(data.get("media"), dict) else {}
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        for src in (media, user):
            for key in ("name", "display_name", "screen_name", "nickname",
                        "title"):
                if src.get(key):
                    return str(src[key])
        return "头条账号"

    def warmup(self):
        """访问编辑器页收集平台下发的 cookie（如 csrftoken）。

        扫码登录的会话只有 passport 系 cookie；Ace 实测写接口缺
        csrftoken 会以不透明错误码失败（7050 疑似此类）。浏览器打开
        编辑器页时平台会 Set-Cookie，这里模拟这一步。
        """
        for path in ("/profile_v4/graphic/publish", "/profile_v4/"):
            try:
                self.request("GET", MP + path, referer=f"{MP}/",
                             follow_redirects=True)
            except TTError:
                pass
        # csrftoken 由前端 JS 写 document.cookie，服务端不下发；
        # 自生成随机值，请求时 cookie 与 X-CSRFToken 头回显同一值。
        for name in ("csrftoken", "tt_csrf_token"):
            if not self.cookies.get(name):
                self.cookies.set(name, os.urandom(16).hex())
        return sorted({n for n, _d in self.cookies._jar})

    def sign(self, url: str, body: str) -> str:
        """用本地 Node + acrawler_signer.mjs 生成 _signature。

        签名脚本源自 xc-2000/toutiao-auto-publisher（MIT），在 jsdom
        里跑头条官方 acrawler.js。cookie 只经 stdin 传给本机子进程，
        不出本机、不落日志。无签名直发实测被平台以 7050 拒绝。
        """
        script = Path(__file__).resolve().parent / "acrawler_signer.mjs"
        if not script.is_file():
            raise TTError("local", f"签名脚本不存在：{script}")
        node = os.environ.get("TT_NODE", "").strip() or (
            r"D:\OpenMausBot\node\node.exe"
            if os.name == "nt" else "node")
        signer_input = json.dumps({
            "url": url, "method": "POST", "body": body, "aid": AID,
            "user_agent": UA,
            "cookies": {n: v for (n, _d), v in self.cookies._jar.items()},
        }, ensure_ascii=False)
        env = {k: v for k, v in os.environ.items()
               if "proxy" not in k.lower()}
        try:
            done = subprocess.run(
                [node, str(script)], input=signer_input,
                capture_output=True, text=True, encoding="utf-8",
                timeout=30, env=env,
                cwd=str(script.parent),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as e:
            raise TTError("local",
                          f"签名执行失败：{type(e).__name__}: {e}") from e
        if done.returncode != 0:
            detail = (done.stderr.strip().splitlines() or ["未知错误"])[-1]
            raise TTError("local", f"签名执行失败：{detail[:300]}")
        try:
            signature = str(json.loads(done.stdout).get("signature") or "")
        except (AttributeError, json.JSONDecodeError) as e:
            raise TTError("local", "签名响应格式无效") from e
        if not signature:
            raise TTError("local", "签名脚本未返回签名")
        return signature

    def check_session(self) -> dict:
        """取 article/new 默认值（article_ad_type / media_id），兼验登录。"""
        env = self.api(
            "GET",
            "/mp/agw/article/new?article_type=0&format=json&compat=1&column_no=",
            referer=f"{MP}/profile_v4/graphic/publish")
        data = env.get("data") if isinstance(env.get("data"), dict) else {}
        self.article_new_data = data
        raw_ad = data.get("article_ad_type")
        try:
            # 注意：0 是合法值（无广告），不能用 `or 3` 把它改成 3；
            # 新号无广告权限时发 3 可能被平台以 7050 拒绝。
            self.article_ad_type = int(raw_ad) if raw_ad is not None else 3
        except (TypeError, ValueError):
            self.article_ad_type = 3
        media = data.get("media") if isinstance(data.get("media"), dict) else {}
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        self.media_id = str(data.get("media_id") or media.get("id")
                            or media.get("media_id") or user.get("media_id")
                            or "")
        return data

    def list_articles(self, status: str, limit: int) -> list:
        items, page = [], 1
        while len(items) < limit:
            size = min(50, limit - len(items))
            q = urllib.parse.urlencode({
                "status": status, "from_time": 0, "start_time": 0,
                "end_time": 0, "search_word": "", "page": page, "size": size,
            })
            env = self.api("GET", f"/mp/agw/article/list/?{q}",
                           referer=f"{MP}/profile_v4/graphic/articles")
            data = env.get("data") if isinstance(env.get("data"), dict) else {}
            content = data.get("content") or []
            if not content:
                break
            items.extend(content)
            total = data.get("total")
            if total is not None and len(items) >= int(total):
                break
            page += 1
        return items[:limit]

    # -- images ---------------------------------------------------------
    def upload_image(self, path: Path) -> dict:
        """本地图片传头条 CDN。

        选型：Ace 的 /mp/agw/article_material/photo/upload_picture/?type=json
        （字段 upfile，扁平响应 web_url/web_uri/width/height），正文 img 与
        封面 pgc_feed_covers 可共用同一份返回值；xc 的 /spice/image 只在
        封面路径验证过。封面字段映射（web_url->url, web_uri->uri）未经
        真实账号验证。
        """
        if not path.is_file():
            raise TTError("local", f"图片文件不存在：{path}")
        blob = path.read_bytes()
        if len(blob) > MAX_IMG_BYTES:
            raise TTError("local", f"图片超过 12MB：{path}")
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        boundary = "----ttcli" + os.urandom(10).hex()
        body = b"".join([
            (f"--{boundary}\r\nContent-Disposition: form-data; "
             f'name="upfile"; filename="{path.name}"\r\n'
             f"Content-Type: {mime}\r\n\r\n").encode(),
            blob,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        env = self.api(
            "POST",
            "/mp/agw/article_material/photo/upload_picture/?type=json",
            body=body,
            headers={"Content-Type":
                     f"multipart/form-data; boundary={boundary}"},
            referer=f"{MP}/profile_v4/graphic/publish")
        if not env.get("web_url") or not env.get("web_uri"):
            raise TTError("server",
                          f"图片上传响应缺少 web_url/web_uri：{str(env)[:200]}")
        return {
            "url": str(env["web_url"]),
            "uri": str(env["web_uri"]),
            "width": int(env.get("width") or 0),
            "height": int(env.get("height") or 0),
            "image_type": int(env.get("image_type") or 1),
            "mime_type": str(env.get("mime_type") or mime),
        }


# ---------------------------------------------------------------- session io

def session_path() -> Path:
    return tt_home() / "session.json"


def save_session(cookies: CookieStore, account: str):
    home = tt_home()
    home.mkdir(parents=True, exist_ok=True)
    payload = {
        "account": account,
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "cookies": cookies.to_list(),
    }
    p = session_path()
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    if os.name == "nt":  # Windows 收紧 ACL：去继承，只留当前用户
        try:
            import subprocess
            user = os.environ.get("USERNAME", "")
            if user:
                subprocess.run(
                    ["icacls", str(p), "/inheritance:r",
                     "/grant:r", f"{user}:F"],
                    capture_output=True, timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass


def load_client(transport=None) -> Client:
    p = session_path()
    if not p.is_file():
        raise TTError("auth", f"未找到登录会话 {p}，请先 auth login")
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise TTError("local", f"登录会话文件损坏：{e}") from e
    cookies = CookieStore.from_list(payload.get("cookies"))
    if not cookies:
        raise TTError("auth", "登录会话为空，请重新 auth login")
    client = Client(cookies, transport=transport)
    client.account = str(payload.get("account") or "")
    return client


# ---------------------------------------------------------------- markdown

_IMG_MD = re.compile(r"!\[([^\]]{0,500})\]\(([^)\s]{1,2000})\)")
_LINK_MD = re.compile(r"(?<!!)\[([^\]]{1,500})\]\(([^)\s]{1,2000})\)")


def _safe_url(u: str) -> str:
    u = re.sub(r"[\x00-\x20\x7f]", "", u or "")
    m = re.match(r"(?i)([a-z][a-z0-9+.\-]*):", u)
    if m and m.group(1).lower() not in ("http", "https", "mailto"):
        return "#"
    return u.replace('"', "%22").replace("'", "%27")


def _inline(t: str) -> str:
    t = html_mod.escape(t, quote=False).replace("\x00", "")
    spans = []

    def stash(m):
        spans.append("<code>" + m.group(1) + "</code>")
        return f"\x00{len(spans) - 1}\x00"

    t = re.sub(r"`([^`]+)`", stash, t)
    t = _IMG_MD.sub(
        lambda m: f'<img src="{_safe_url(m.group(2))}" '
                  f'alt="{html_mod.escape(m.group(1), quote=True)}">', t)
    t = _LINK_MD.sub(
        lambda m: f'<a href="{_safe_url(m.group(2))}">{m.group(1)}</a>', t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", t)
    return re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], t)


def md_to_html(src: str) -> str:
    src = (src or "").strip()
    blocks = []
    for i, part in enumerate(re.split(r"(?ms)^(```.*?(?:\n```[ \t]*$|\Z))", src)):
        if i % 2 == 1:
            code = re.sub(r"\A```[^\n]*\n?", "", part)
            code = re.sub(r"\n?```[ \t]*\Z", "", code)
            blocks.append("<pre><code>" + html_mod.escape(code)
                          + "</code></pre>")
            continue
        for b in re.split(r"\n[ \t]*\n", part):
            b = b.strip("\n")
            if not b.strip():
                continue
            f = b.lstrip()
            m = re.match(r"(#{1,6})\s+(.*)", f)
            if m:
                # 头条编辑器只有一级小标题（h2）；h3+ 会被平台压成正文同字号。
                # 统一映射 h2 并加粗，确保小标题明显区别于正文。
                blocks.append(f"<h2><strong>{_inline(m.group(2).strip())}</strong></h2>")
            elif re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", f.strip()):
                blocks.append("<hr>")
            elif f.startswith(">"):
                inner = re.sub(r"^>\s?", "", b, flags=re.M).replace("\n", " ")
                blocks.append(f"<blockquote><p>{_inline(inner)}</p></blockquote>")
            elif re.match(r"[-*+]\s+", f):
                items = [_inline(re.sub(r"^[-*+]\s+", "", ln))
                         for ln in b.split("\n") if ln.strip()]
                blocks.append("<ul>" + "".join(f"<li>{x}</li>" for x in items)
                              + "</ul>")
            elif re.match(r"\d+[.)]\s+", f):
                items = [_inline(re.sub(r"^\d+[.)]\s+", "", ln))
                         for ln in b.split("\n") if ln.strip()]
                blocks.append("<ol>" + "".join(f"<li>{x}</li>" for x in items)
                              + "</ol>")
            elif _IMG_MD.fullmatch(f.strip()):
                blocks.append(_inline(f.strip()))
            else:
                blocks.append("<p>" + _inline(b.replace("\n", " ").strip())
                              + "</p>")
    return "\n".join(blocks)


def find_local_images(md_text: str) -> list:
    """返回正文引用的本地图片路径（相对 md 文件目录解析由调用方做）。"""
    refs = []
    for _alt, src in _IMG_MD.findall(md_text):
        if not re.match(r"(?i)^(https?:)?//", src):
            refs.append(src)
    return refs


# ------------------------------------------------------- browser bridge
# 直发 HTTP（urllib TLS 指纹 + 无页面 SDK 安全参数）实测被平台以 7050
# 拒绝。xc-2000 默认走 Chrome 协议桥：离屏浏览器打开编辑器页，页面
# SDK 给 fetch 附动态安全参数后再发。这里用标准库实现最小 CDP 客户端。

class _WsClient:
    def __init__(self, url: str, timeout: float = 60):
        parts = urllib.parse.urlsplit(url)
        self.sock = socket.create_connection(
            (parts.hostname, parts.port or 80), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        req = (f"GET {path} HTTP/1.1\r\nHost: {parts.hostname}:"
               f"{parts.port}\r\nUpgrade: websocket\r\n"
               "Connection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\n"
               "Sec-WebSocket-Version: 13\r\n\r\n")
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise TTError("local", "CDP WebSocket 握手失败")
            buf += chunk
        if b" 101" not in buf.split(b"\r\n", 1)[0]:
            raise TTError("local", "CDP WebSocket 握手被拒")
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self._next_id = 1

    def _send_frame(self, opcode: int, payload: bytes):
        mask = os.urandom(4)
        header = bytes([0x80 | opcode])
        n = len(payload)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise TTError("local", "CDP 连接断开")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _recv_message(self) -> str:
        chunks = []
        while True:
            b0, b1 = self._read_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read_exact(8))[0]
            payload = self._read_exact(n) if n else b""
            if opcode == 9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 8:
                raise TTError("local", "CDP 连接被关闭")
            chunks.append(payload)
            if fin:
                return b"".join(chunks).decode("utf-8", "replace")

    def call(self, method: str, params: dict | None = None) -> dict:
        mid = self._next_id
        self._next_id += 1
        self._send_frame(1, json.dumps(
            {"id": mid, "method": method, "params": params or {}},
            ensure_ascii=False).encode("utf-8"))
        while True:
            msg = json.loads(self._recv_message())
            if msg.get("id") != mid:
                continue
            if "error" in msg:
                raise TTError("local", f"CDP {method}: {msg['error']}")
            result = msg.get("result")
            return result if isinstance(result, dict) else {}

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "awaitPromise": True})
        if result.get("exceptionDetails"):
            exc = result["exceptionDetails"].get("exception") or {}
            raise TTError("local",
                          f"页面脚本失败：{exc.get('description', '')[:300]}")
        value = result.get("result") or {}
        if value.get("subtype") == "error":
            raise TTError("local",
                          f"页面脚本失败：{str(value.get('description'))[:300]}")
        return value.get("value")

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


def _find_edge() -> Path:
    env = os.environ.get("TT_EDGE", "").strip()
    candidates = [env] if env else []
    candidates += [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    raise TTError("local", "未找到 Edge/Chrome，可用 TT_EDGE 指定路径")


def _bridge_eval(client: "Client", page_url: str, script: str,
                 wait_sdk: float = 12, avatar_file: str | None = None):
    """离屏 Edge 打开指定页，注入本地会话，在页面上下文执行 script。

    cookie 只经 CDP 注入本机离屏浏览器，不出本机、不落日志。
    返回 script 的求值结果（returnByValue）。
    """
    exe = _find_edge()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    profile_root = tt_home() / "browser-profiles"
    profile_root.mkdir(parents=True, exist_ok=True)
    profile_dir = Path(tempfile.mkdtemp(prefix="run-", dir=profile_root))
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    proc = subprocess.Popen(
        [str(exe), f"--remote-debugging-port={port}",
         f"--user-data-dir={profile_dir}",
         "--window-position=-32000,-32000", "--window-size=1280,900",
         "--no-first-run", "--no-default-browser-check",
         "--disable-gpu", "--disable-dev-shm-usage", "about:blank"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    debug = f"http://127.0.0.1:{port}"
    cdp = None
    try:
        deadline = time.monotonic() + 30
        targets = None
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                        f"{debug}/json/list", timeout=3) as resp:
                    targets = json.loads(resp.read().decode())
                if targets:
                    break
            except (OSError, json.JSONDecodeError):
                time.sleep(0.5)
        if not targets:
            raise TTError("local", "离屏浏览器调试端口未就绪")
        ws_url = next((t["webSocketDebuggerUrl"] for t in targets
                       if t.get("type") == "page"
                       and t.get("webSocketDebuggerUrl")), "")
        if not ws_url:
            raise TTError("local", "离屏浏览器无可用页面目标")
        cdp = _WsClient(ws_url, timeout=90)
        cdp.call("Network.enable")
        cdp.call("Page.enable")
        cdp.call("Network.clearBrowserCookies")
        cookie_params = [
            {"name": n, "value": v, "url": f"{MP}/", "secure": True}
            for (n, _d), v in client.cookies._jar.items() if n]
        if not cookie_params:
            raise TTError("auth", "浏览器桥缺少登录 cookie")
        cdp.call("Network.setCookies", {"cookies": cookie_params})
        nav = cdp.call("Page.navigate", {"url": page_url})
        if nav.get("errorText"):
            raise TTError("local", f"打开页面失败：{nav['errorText']}")
        deadline = time.monotonic() + 45
        state = {}
        while time.monotonic() < deadline:
            value = cdp.evaluate(
                "({ready: document.readyState, url: location.href,"
                " host: location.host})")
            if isinstance(value, dict):
                state = value
                if value.get("ready") == "complete" \
                        and value.get("host") == "mp.toutiao.com":
                    break
            time.sleep(0.4)
        else:
            raise TTError("local", f"页面加载超时：{state}")
        if "/auth/page/login" in str(state.get("url") or ""):
            raise TTError("auth", "页面登录状态失效，请重新 auth login")
        if wait_sdk:
            time.sleep(wait_sdk)  # 等页面安全 SDK 就绪（xc 同款等待）
        if avatar_file:
            cdp.call("DOM.enable")
            doc = cdp.call("DOM.getDocument", {"depth": -1})
            root_id = (doc.get("root") or {}).get("nodeId")
            found = cdp.call("DOM.querySelector", {
                "nodeId": root_id, "selector": "input[type='file']"})
            node_id = found.get("nodeId")
            if not node_id:
                raise TTError("local", "页面上没找到头像文件输入框")
            cdp.call("DOM.setFileInputFiles",
                     {"nodeId": node_id, "files": [avatar_file]})
            time.sleep(3)  # 等上传/裁剪弹窗
        return cdp.evaluate(script)
    finally:
        if cdp is not None:
            cdp.close()
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
            except OSError:
                pass
        shutil.rmtree(profile_dir, ignore_errors=True)


def _bridge_fetch(client: "Client", page_url: str, request_url: str,
                  method: str = "GET", body: str | None = None,
                  content_type: str | None = None,
                  wait_sdk: float = 12) -> dict:
    """在页面上下文里 fetch 一个接口，返回解析后的 JSON envelope。"""
    headers = {"Accept": "application/json, text/plain, */*"}
    if content_type:
        headers["Content-Type"] = content_type
    script = f"""
    (async () => {{
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 60000);
      try {{
        const response = await fetch({json.dumps(request_url)}, {{
          method: {json.dumps(method)}, credentials: 'include',
          headers: {json.dumps(headers)},
          body: {json.dumps(body, ensure_ascii=False)},
          signal: controller.signal}});
        return {{status: response.status, body: await response.text()}};
      }} catch (error) {{
        return {{status: 0, error: String(error), body: ''}};
      }} finally {{ clearTimeout(timeoutId); }}
    }})()
    """
    result = _bridge_eval(client, page_url, script, wait_sdk=wait_sdk)
    if not isinstance(result, dict):
        raise TTError("local", "浏览器桥请求未返回结果")
    if result.get("error"):
        raise TTError("local", f"浏览器桥请求失败：{result['error'][:300]}")
    status = int(result.get("status") or 0)
    text = str(result.get("body") or "")
    if status >= 400 or status == 0:
        raise TTError("server", f"浏览器桥请求 HTTP {status}：{text[:300]}")
    try:
        env_resp = json.loads(text)
    except json.JSONDecodeError:
        raise TTError("server",
                      f"浏览器桥响应非 JSON：{text[:300]}") from None
    if not isinstance(env_resp, dict):
        raise TTError("server", "浏览器桥响应不是 JSON 对象")
    return env_resp


def bridge_publish(client: "Client", params: dict, body: str) -> dict:
    """离屏 Edge 打开编辑器页，在页面上下文里发存草稿请求。"""
    request_url = "/mp/agw/article/publish/?" + urllib.parse.urlencode(params)
    return _bridge_fetch(
        client, f"{MP}/profile_v4/graphic/publish", request_url,
        method="POST", body=body,
        content_type="application/x-www-form-urlencoded;charset=UTF-8")


# ---------------------------------------------------------------- payload

def build_draft_payload(title, body_html, summary, cover, article_ad_type,
                        media_id="", cover_type=2, pgc_id="", save=0):
    """组装存草稿 payload。save 固定 0（草稿），无任何发布分支。

    字段参考 xc-2000 build_payload 的 draft 模式。
    """
    content = re.sub(r"<p>(?!\s*<img)(?![^>]*data-track=)",
                     '<p data-track="1">', body_html)
    plain = re.sub(r"<[^>]+>", "", content).replace("&nbsp;", " ").strip()
    covers = []
    if cover:
        covers.append({"url": cover["url"], "uri": cover["uri"],
                       "width": cover["width"], "height": cover["height"]})
    extra = {
        "content_source": 100000000402,
        "content_word_cnt": len(plain),
        "is_multi_title": 0,
        "sub_titles": [],
        "gd_ext": {"entrance": "", "from_page": "publisher_mp",
                   "enter_from": "PC", "device_platform": "mp",
                   "is_message": 0},
        "tuwen_wtt_transfer_switch": "1",
    }
    payload = {
        "source": 29,
        "extra": json.dumps(extra, ensure_ascii=False, separators=(",", ":")),
        "title": title,
        "content": content,
        "title_id": f"{int(time.time() * 1000)}_{media_id}" if media_id else "",
        "search_creation_info": json.dumps(
            {"searchTopOne": 0, "abstract": summary or "", "clue_id": ""},
            ensure_ascii=False, separators=(",", ":")),
        "mp_editor_stat": "{}",
        "is_refute_rumor": 0,
        # save=0 存草稿（xc build_payload draft 模式 + wechatsync 适配器
        # 一致）；save=1 为正式发布，本 CLI 永不发送该值。
        "save": int(save),
        "entrance": "",
        "timer_status": 0,
        "timer_time": "",
        "article_type": 0,
        "pgc_id": str(pgc_id or ""),
        "educluecard": "",
        "draft_form_data": json.dumps({"coverType": int(cover_type)},
                                      separators=(",", ":")),
        "pgc_feed_covers": json.dumps(covers, ensure_ascii=False,
                                      separators=(",", ":")),
        "article_ad_type": int(article_ad_type),
        "is_fans_article": 0,
        "govern_forward": 0,
        "praise": 0,
        "disable_praise": 0,
        "tree_plan_article": 0,
        "star_order_id": "",
        "star_order_name": "",
        "customer_nick_name": "",
        "activity_tag": 0,
        "trends_writing_tag": "",
        "claim_exclusive": 0,
    }
    if cover:
        payload["ic_uri_list"] = cover["uri"]
    return payload


def validate_title(title: str):
    n = len(title or "")
    if not 2 <= n <= 30:
        raise TTError("local", f"标题须 2-30 字，当前 {n} 字")


# ---------------------------------------------------------------- commands

def cmd_auth_login(args, transport=None, sleep=None, now=None):
    sleep = sleep or time.sleep
    now = now or time.time
    client = Client(transport=transport)
    home = tt_home()
    home.mkdir(parents=True, exist_ok=True)
    qr_path = home / "login-qr.png"

    def fetch_qr():
        q = urllib.parse.urlencode(
            {"aid": AID, "service": MP, "need_logo": 1})
        status, text, _ = client.request(
            "GET", f"{SSO}/get_qrcode/?{q}", referer=f"{MP}/")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            raise TTError("server",
                          f"二维码接口返回非 JSON（HTTP {status}）") from None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or not data.get("token") \
                or not data.get("qrcode"):
            msg = payload.get("description") or payload.get("message") or ""
            raise TTError("server", f"二维码创建失败：{msg}")
        return str(data["token"]), str(data["qrcode"])

    def write_qr(qrcode_b64: str):
        raw = qrcode_b64.strip()
        if raw.startswith("data:image/"):
            raw = raw.split(",", 1)[-1]
        qr_path.write_bytes(base64.b64decode(raw))

    token, qrcode = fetch_qr()
    write_qr(qrcode)
    out({"status": "waiting_scan", "qr_path": str(qr_path),
         "expires_in_seconds": 180})
    sys.stdout.flush()

    deadline = now() + 180
    last_status = ""
    while now() < deadline:
        sleep(2)
        q = urllib.parse.urlencode(
            {"aid": AID, "service": MP, "token": token, "need_logo": 1})
        status, text, _ = client.request(
            "GET", f"{SSO}/check_qrconnect/?{q}", referer=f"{MP}/")
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            raise TTError("server",
                          f"登录状态接口返回非 JSON（HTTP {status}）") from None
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise TTError("server", "登录状态接口响应异常")
        raw_status = str(data.get("status", ""))
        if raw_status != last_status:
            last_status = raw_status
            label = {"1": "new", "2": "scanned", "3": "confirmed",
                     "4": "refresh", "5": "expired"}.get(raw_status,
                                                          raw_status)
            print(json.dumps({"status": label}, ensure_ascii=False),
                  flush=True)
        if raw_status == "4" and data.get("token") and data.get("qrcode"):
            token = str(data["token"])
            write_qr(str(data["qrcode"]))
            deadline = now() + 180
            continue
        if raw_status == "5":
            raise TTError("auth", "二维码已过期，请重新 auth login")
        if raw_status == "3":
            redirect_url = str(data.get("redirect_url") or "")
            if not redirect_url:
                raise TTError("auth", "扫码已确认，但响应缺少 redirect_url")
            client.request("GET", redirect_url, referer=f"{MP}/",
                           follow_redirects=True)
            profile = client.profile()
            name = client.account_name(profile)
            if not client.cookies:
                raise TTError("auth", "登录成功但未收集到 cookie")
            save_session(client.cookies, name)
            try:
                qr_path.unlink()
            except OSError:
                pass
            out({"status": "confirmed", "account": name,
                 "session": str(session_path())})
            return 0
    raise TTError("auth", "扫码超时（180 秒），请重新 auth login")


def cmd_auth_status(args, transport=None):
    client = load_client(transport=transport)
    profile = client.profile()
    out({"status": "logged_in", "account": client.account_name(profile)})
    return 0


def cmd_debug_session(args, transport=None):
    """只读诊断：平台默认值与资料结构（键名/标量），不输出 cookie。"""
    client = load_client(transport=transport)
    client.warmup()
    try:
        save_session(client.cookies,
                     getattr(client, "account", "") or "头条账号")
    except OSError:
        pass
    profile = client.profile()
    data = client.check_session()

    def shape(d):
        if not isinstance(d, dict):
            return type(d).__name__
        return {k: (sorted(v.keys()) if isinstance(v, dict)
                    else v if isinstance(v, (int, float, bool))
                    or v is None
                    else str(v)[:60] if isinstance(v, str)
                    else type(v).__name__)
                for k, v in d.items()}

    out({
        "account": client.account_name(profile),
        "profile_shape": shape(profile),
        "article_new_shape": shape(data),
        "article_ad_type": client.article_ad_type,
        "media_id_present": bool(client.media_id),
        "cookie_names": sorted({n for n, _d in client.cookies._jar}),
    })
    return 0


def _fmt_article(a: dict) -> dict:
    pgc = a.get("pgc_id") or a.get("item_id") or a.get("id")
    return {
        "pgc_id": str(pgc) if pgc is not None else None,
        "title": a.get("title"),
        "is_draft": bool(a.get("is_draft")),
        "status_desc": a.get("status_desc"),
        "read_count": a.get("go_detail_count_v2"),
        "comment_count": a.get("comment_count"),
        "digg_count": a.get("digg_count"),
        "create_time": a.get("create_time"),
    }


def _profile_summary(client: "Client") -> dict:
    """只读当前账号资料：article/new 的 media 字段 + get_media_info。"""
    data = client.check_session()
    media = data.get("media") if isinstance(data.get("media"), dict) else {}
    info = {}
    try:
        env = client.api("GET", "/mp/agw/media/get_media_info",
                         referer=f"{MP}/profile_v4/")
        d = env.get("data") if isinstance(env.get("data"), dict) else {}
        user = d.get("user") if isinstance(d.get("user"), dict) else {}
        m2 = d.get("media") if isinstance(d.get("media"), dict) else {}
        info = {
            "screen_name": user.get("screen_name"),
            "https_avatar_url": user.get("https_avatar_url"),
            "media_name": m2.get("name"),
            "media_description": m2.get("description"),
        }
    except TTError as e:
        info = {"get_media_info_error": str(e)[:200]}
    limits = {}
    for ep in ("/mp/agw/media/can_modify_media_base_info",
               "/mp/agw/media/can_modify_real_name",
               "/mp/agw/media/edit_media_account_info"):
        try:
            env = client.api("GET", ep, referer=f"{MP}/profile_v4/personal/info")
            d = env.get("data")
            if isinstance(d, dict):
                limits[ep] = {k: v for k, v in d.items()
                              if isinstance(v, (int, float, bool)) or v is None
                              or (isinstance(v, str) and len(v) <= 80
                                  and not any(s in k for s in
                                              ("phone", "mobile", "email",
                                               "id_card", "real_name")))}
            else:
                limits[ep] = d
        except TTError as e:
            limits[ep] = {"error": str(e)[:160]}
    perms = data.get("media_permissions") or {}
    return {
        "name": media.get("name"),
        "description": media.get("description"),
        "avatar_url": media.get("avatar_url"),
        "avatar_uri": media.get("avatar_uri"),
        "fans_count": media.get("fans_count"),
        "level": media.get("level"),
        "type": media.get("type"),
        "category": media.get("category"),
        "ads_permission": media.get("ads_permission"),
        "income_type": media.get("income_type"),
        "article_ad_type": client.article_ad_type,
        "has_origion_permission": perms.get("has_origion_permission"),
        "get_media_info": info,
        "modify_limits": limits,
    }


def cmd_profile_show(args, transport=None):
    client = load_client(transport=transport)
    out(_profile_summary(client))
    return 0


def cmd_profile_probe(args, transport=None):
    """只读探查后台页面结构（链接/输入框/按钮/接口资源），不写任何东西。"""
    client = load_client(transport=transport)
    page = args.url if args.url.startswith("http") else MP + args.url
    script = """
    (() => {
      const txt = (document.body ? document.body.innerText : '')
        .replace(/\\s+/g, ' ').slice(0, 3000);
      const links = [...document.querySelectorAll('a')]
        .map(a => ({text: (a.innerText || '').trim().slice(0, 40),
                    href: a.getAttribute('href') || ''}))
        .filter(x => x.text || x.href).slice(0, 120);
      const inputs = [...document.querySelectorAll('input, textarea')]
        .map(el => ({tag: el.tagName, type: el.type || '',
                     placeholder: el.placeholder || '',
                     value: (el.value || '').slice(0, 80),
                     name: el.name || ''})).slice(0, 60);
      const buttons = [...document.querySelectorAll('button')]
        .map(b => (b.innerText || '').trim().slice(0, 30))
        .filter(Boolean).slice(0, 60);
      const resources = performance.getEntriesByType('resource')
        .map(r => r.name).filter(u => u.includes('/mp/agw/'))
        .map(u => u.split('?')[0]).slice(0, 80);
      return {url: location.href, title: document.title, text: txt,
              links, inputs, buttons, resources};
    })()
    """
    result = _bridge_eval(client, page, script, wait_sdk=6)
    out(result if isinstance(result, dict) else {"result": result})
    return 0


def cmd_profile_edit_probe(args, transport=None):
    """打开资料页点某字段的「编辑」，只看弹窗结构与请求，不提交。"""
    client = load_client(transport=transport)
    idx = {"name": 0, "description": 1}.get(args.field, 0)
    script = f"""
    (async () => {{
      const reqs = [];
      const ofetch = window.fetch;
      window.fetch = async (...a) => {{
        const r = await ofetch(...a);
        try {{ reqs.push({{method: (a[1] && a[1].method) || 'GET',
          url: String(a[0]).split('?')[0],
          body: String((a[1] && a[1].body) || '').slice(0, 300)}}); }}
        catch (e) {{}}
        return r;
      }};
      const xo = XMLHttpRequest.prototype.open;
      const xs = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (m, u) {{
        this.__m = m; this.__u = u; return xo.apply(this, arguments); }};
      XMLHttpRequest.prototype.send = function (b) {{
        try {{ reqs.push({{method: this.__m,
          url: String(this.__u).split('?')[0],
          body: String(b || '').slice(0, 300)}}); }} catch (e) {{}}
        return xs.apply(this, arguments); }};
      const btns = [...document.querySelectorAll('button')]
        .filter(b => (b.innerText || '').trim() === '编辑');
      if (btns[{idx}]) btns[{idx}].click();
      await new Promise(r => setTimeout(r, 2500));
      const inputs = [...document.querySelectorAll('input, textarea')]
        .map(el => ({{tag: el.tagName, type: el.type || '',
          placeholder: el.placeholder || '',
          value: (el.value || '').slice(0, 100),
          maxLength: el.maxLength}}));
      const buttons = [...document.querySelectorAll('button')]
        .map(b => (b.innerText || '').trim().slice(0, 30)).filter(Boolean);
      const text = (document.body ? document.body.innerText : '')
        .replace(/\\s+/g, ' ').slice(-1500);
      return {{url: location.href, edit_buttons: btns.length,
               inputs, buttons, text, requests: reqs.slice(-20)}};
    }})()
    """
    result = _bridge_eval(client, f"{MP}/profile_v4/personal/info",
                          script, wait_sdk=6)
    out(result if isinstance(result, dict) else {"result": result})
    return 0


def cmd_profile_update(args, transport=None):
    """改名/简介/头像：离屏浏览器打开资料页，页面 DOM 提交。

    改名 180 天只能 1 次：候选名依次试，任一成功（弹窗关闭且页面
    出现新名，或接口明确成功）立刻停，不再试后面的。头像经 CDP
    setFileInputFiles 喂给页面文件框，再点裁剪/保存确认。
    """
    names = []
    if args.name:
        names.append(args.name)
    names += [n.strip() for n in (args.name_candidates or "").split(",")
              if n.strip()]
    if not (names or args.description or args.avatar):
        raise TTError("local", "至少给 --name/--description/--avatar 之一")
    for n in names:
        if not 2 <= len(n) <= 10:
            raise TTError("local", f"账号名须 2-10 字：{n}")
    if args.avatar and not Path(args.avatar).is_file():
        raise TTError("local", f"头像文件不存在：{args.avatar}")
    if not args.confirm:
        out({"dry_run": True, "names": names,
             "description": args.description, "avatar": args.avatar,
             "note": "未联网、未修改。加 --confirm 才真正提交"})
        return 0

    client = load_client(transport=transport)
    before = _profile_summary(client)
    script = """
    (async () => {
      const NAMES = %s, DESC = %s, HAS_AVATAR = %s;
      const reqs = [];
      const ofetch = window.fetch;
      window.fetch = async (...a) => {
        const r = await ofetch(...a);
        try {
          const url = String(a[0]);
          if (url.includes('/mp/agw/')) {
            const body = await r.clone().text().catch(() => '');
            reqs.push({method: (a[1] && a[1].method) || 'GET',
              url: url.split('?')[0],
              req_body: String((a[1] && a[1].body) || '').slice(0, 400),
              status: r.status, resp_body: body.slice(0, 400)});
          }
        } catch (e) {}
        return r;
      };
      const xo = XMLHttpRequest.prototype.open;
      const xs = XMLHttpRequest.prototype.send;
      XMLHttpRequest.prototype.open = function (m, u) {
        this.__m = m; this.__u = u; return xo.apply(this, arguments); };
      XMLHttpRequest.prototype.send = function (b) {
        const self = this;
        this.addEventListener('load', () => {
          try {
            const url = String(self.__u);
            if (url.includes('/mp/agw/')) reqs.push({method: self.__m,
              url: url.split('?')[0],
              req_body: String(b || '').slice(0, 400),
              status: self.status,
              resp_body: String(self.responseText || '').slice(0, 400)});
          } catch (e) {}
        });
        return xs.apply(this, arguments); };
      const wait = ms => new Promise(r => setTimeout(r, ms));
      const bodyText = () => (document.body ? document.body.innerText : '')
        .replace(/\\s+/g, ' ');
      const editBtns = () => [...document.querySelectorAll('button')]
        .filter(b => (b.innerText || '').trim() === '编辑');
      const saveBtn = () => [...document.querySelectorAll('button')]
        .filter(b => ['保存', '确定', '确认'].includes(
          (b.innerText || '').trim())).pop();
      const setVal = (el, v) => {
        const proto = el.tagName === 'TEXTAREA'
          ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
      };
      const dialogInput = (tag) => [...document.querySelectorAll(tag)]
        .filter(el => el.type !== 'file' && el.offsetParent !== null).pop();
      const results = {};

      if (HAS_AVATAR) {
        // 文件已由 CDP 喂入，等裁剪/确认弹窗，点确认类按钮
        await wait(2500);
        const before = bodyText().slice(-600);
        let clicked = '';
        for (let i = 0; i < 6; i++) {
          const btn = [...document.querySelectorAll('button')]
            .filter(b => ['保存', '确定', '确认', '完成', '裁剪并保存']
              .includes((b.innerText || '').trim())
              && b.offsetParent !== null).pop();
          if (!btn) break;
          clicked = (btn.innerText || '').trim();
          btn.click();
          await wait(3000);
        }
        results.avatar = {clicked, dialog_text: before,
                          tail: bodyText().slice(-600)};
      }

      for (const name of NAMES) {
        const btns = editBtns();
        if (!btns[0]) { results.name = {error: '没找到用户名编辑按钮'};
                        break; }
        btns[0].click();
        await wait(1800);
        const input = dialogInput('input');
        if (!input) { results.name = {error: '没找到用户名输入框'}; break; }
        setVal(input, name);
        await wait(600);
        const sb = saveBtn();
        if (!sb) { results.name = {error: '没找到保存按钮'}; break; }
        sb.click();
        await wait(3500);
        const tail = bodyText().slice(-800);
        const stillOpen = !!dialogInput('input')
          && bodyText().includes('编辑用户名');
        results.name = {tried: name, dialog_still_open: stillOpen, tail};
        if (!stillOpen) break;  // 成功或进入审核，不再试备选
        const cancel = [...document.querySelectorAll('button')]
          .filter(b => (b.innerText || '').trim() === '取消').pop();
        if (cancel) { cancel.click(); await wait(800); }
      }

      if (DESC) {
        const btns = editBtns();
        if (!btns[1]) {
          results.description = {error: '没找到简介编辑按钮'};
        } else {
          btns[1].click();
          await wait(1800);
          const ta = dialogInput('textarea') || dialogInput('input');
          if (!ta) {
            results.description = {error: '没找到简介输入框'};
          } else {
            setVal(ta, DESC);
            await wait(600);
            const sb = saveBtn();
            if (sb) sb.click();
            await wait(3500);
            results.description = {
              tail: bodyText().slice(-800),
              dialog_still_open: bodyText().includes('编辑用户简介')
                || bodyText().includes('编辑简介')};
          }
        }
      }
      return {results, requests: reqs.slice(-24),
              tail: bodyText().slice(-800)};
    })()
    """ % (json.dumps(names, ensure_ascii=False),
           json.dumps(args.description or "", ensure_ascii=False),
           "true" if args.avatar else "false")
    result = _bridge_eval(client, f"{MP}/profile_v4/personal/info",
                          script, wait_sdk=6,
                          avatar_file=str(Path(args.avatar).resolve())
                          if args.avatar else None)
    time.sleep(2)
    after = _profile_summary(client)
    out({"before": {k: before.get(k) for k in
                    ("name", "description", "avatar_uri")},
         "page_result": result,
         "after": after})
    return 0

def cmd_article_show(args, transport=None):
    """只读回读单篇文章：列表状态 + 尝试取正文 HTML 查小标题/图片。"""
    client = load_client(transport=transport)
    client.warmup()
    items = client.list_articles("all", 50)
    mine = [a for a in items
            if str(a.get("pgc_id") or a.get("item_id") or "") == str(args.pgc_id)]
    result = {"pgc_id": str(args.pgc_id),
              "list_entry": _fmt_article(mine[0]) if mine else None,
              "copies_in_list": len(mine)}
    # 尝试编辑器取文接口（只读 GET），拿到 content 就查标题标签与图数
    for ep in (f"/mp/agw/article/get_article?pgc_id={args.pgc_id}",
               f"/mp/agw/article/edit?pgc_id={args.pgc_id}",
               f"/mp/agw/article/new?article_type=0&format=json&compat=1&pgc_id={args.pgc_id}"):
        try:
            env = client.api("GET", ep, referer=f"{MP}/profile_v4/graphic/publish?pgc_id={args.pgc_id}")
        except TTError as e:
            result.setdefault("probe_errors", []).append(f"{ep.split('?')[0]}: {str(e)[:120]}")
            continue
        data = env.get("data") if isinstance(env.get("data"), dict) else {}
        content = ""
        for holder in (data, data.get("article") if isinstance(data.get("article"), dict) else {}):
            if isinstance(holder, dict) and isinstance(holder.get("content"), str) and len(holder["content"]) > 200:
                content = holder["content"]; break
        if content:
            result["content_endpoint"] = ep.split("?")[0]
            result["content_chars"] = len(content)
            result["headings"] = re.findall(r"<h[1-6][^>]*>.*?</h[1-6]>", content)[:10]
            result["img_count"] = content.count("<img")
            result["cover_present"] = bool(data.get("pgc_feed_covers") or data.get("covers"))
            break
        result.setdefault("probe_no_content", []).append(ep.split("?")[0])
    out(result)
    return 0


def cmd_articles_list(args, transport=None):
    client = load_client(transport=transport)
    items = client.list_articles(args.status, args.limit)
    out({"status": args.status, "count": len(items),
         "articles": [_fmt_article(a) for a in items]})
    return 0


def cmd_draft_save(args, transport=None):
    validate_title(args.title)
    content_path = Path(args.content_file)
    if not content_path.is_file():
        raise TTError("local", f"正文文件不存在：{content_path}")
    md_text = content_path.read_text(encoding="utf-8")
    if not md_text.strip():
        raise TTError("local", "正文为空")
    base_dir = content_path.resolve().parent
    local_refs = find_local_images(md_text)
    remote_refs = [src for _a, src in _IMG_MD.findall(md_text)
                   if re.match(r"(?i)^https?://", src)
                   and not re.search(r"(toutiao|byteimg|pstatp)\.com", src)]
    if remote_refs:
        raise TTError(
            "local",
            "正文含外链图片，头条会整篇拒绝（7115）；请先下载为本地图片："
            + ", ".join(remote_refs[:5]))
    img_paths = {}
    for ref in local_refs:
        p = (base_dir / urllib.parse.unquote(ref)).resolve()
        if not p.is_file():
            raise TTError("local", f"正文图片不存在：{ref}（解析为 {p}）")
        img_paths[ref] = p
    cover_path = None
    if args.cover:
        cover_path = Path(args.cover)
        if not cover_path.is_file():
            raise TTError("local", f"封面文件不存在：{cover_path}")

    body_html = md_to_html(md_text)

    if not args.confirm:
        payload = build_draft_payload(args.title, body_html, args.summary,
                                      None, article_ad_type=3)
        out({
            "dry_run": True,
            "note": "未联网、未写草稿。加 --confirm 才真正存草稿（save=0）",
            "title": args.title,
            "save": payload["save"],
            "content_html_chars": len(body_html),
            "local_images": [str(p) for p in img_paths.values()],
            "cover": str(cover_path) if cover_path else None,
            "summary": args.summary or "",
            "payload_keys": sorted(payload.keys()),
        })
        return 0

    client = load_client(transport=transport)
    client.warmup()  # 收 csrftoken 等编辑器页下发的 cookie
    try:
        save_session(client.cookies,
                     getattr(client, "account", "") or "头条账号")
    except OSError:
        pass
    client.check_session()  # 取 article_ad_type / media_id 并验登录

    # 先传全部图片，任一失败整篇中止，不存残缺草稿。
    uploaded = {}
    for ref, p in img_paths.items():
        uploaded[ref] = client.upload_image(p)
    for ref, info in uploaded.items():
        tag = (f'<img src="{html_mod.escape(info["url"], quote=True)}" '
               f'img_width="{info["width"]}" img_height="{info["height"]}" '
               f'image_type="{info["image_type"]}" '
               f'mime_type="{html_mod.escape(info["mime_type"], quote=True)}" '
               f'web_uri="{html_mod.escape(info["uri"], quote=True)}">')
        body_html = re.sub(
            r'<img src="' + re.escape(_safe_url(ref)) + r'"[^>]*>', tag,
            body_html)
    if "<img" in body_html and "web_uri=" not in body_html:
        raise TTError("local", "正文仍有未转存的图片标签，中止存稿")

    cover = client.upload_image(cover_path) if cover_path else None
    ad_type = (args.ad_type if getattr(args, "ad_type", None) is not None
               else client.article_ad_type)
    pgc_id_in = getattr(args, "pgc_id", "") or ""
    save_val = int(getattr(args, "save", 0) or 0)
    if save_val == 1 and not pgc_id_in:
        raise TTError("local", "save=1 只允许带 --pgc-id 原地编辑已发布文章，禁止新发")
    payload = build_draft_payload(
        args.title, body_html, args.summary, cover, ad_type,
        client.media_id,
        cover_type=getattr(args, "cover_type", 2),
        pgc_id=pgc_id_in, save=save_val)
    params = {"source": "mp", "type": "article",
              "aid": AID, "mp_publish_ab_val": "0"}
    body = urllib.parse.urlencode(payload)
    if getattr(args, "direct", False):
        if not getattr(args, "no_sign", False):
            unsigned = f"{MP}/mp/agw/article/publish/?" + \
                urllib.parse.urlencode(params)
            params["_signature"] = client.sign(unsigned, body)
        q = urllib.parse.urlencode(params)
        env = client.api(
            "POST", f"/mp/agw/article/publish/?{q}",
            body=body,
            headers={"Content-Type":
                     "application/x-www-form-urlencoded;charset=UTF-8"},
            referer=f"{MP}/profile_v4/graphic/publish")
    else:
        env = bridge_publish(client, params, body)
        code = env.get("code", env.get("err_no"))
        try:
            code = int(code) if code is not None else None
        except (TypeError, ValueError):
            code = None
        if code not in (None, 0):
            msg = str(env.get("message") or env.get("reason") or "")
            raise TTError("param", f"接口错误 code={code}：{msg}",
                          code=code)
    data = env.get("data") if isinstance(env.get("data"), dict) else {}
    pgc_id = str(data.get("pgcId") or data.get("pgc_id") or
                 env.get("pgc_id") or "")
    if not pgc_id:
        raise TTError("server",
                      f"存草稿响应缺少 pgc_id：{str(env)[:300]}")
    # 回读草稿箱确认落盘（只读，失败不掩盖已存结果，如实标注）
    verified = False
    try:
        drafts = client.list_articles("draft", 20)
        verified = any(str(d.get("pgc_id") or d.get("item_id") or "")
                       == pgc_id for d in drafts)
    except TTError:
        verified = False
    out({"ok": True, "draft_only": save_val == 0, "save": save_val, "title": args.title,
         "pgc_id": pgc_id, "verified_in_draft_list": verified,
         "images_uploaded": len(uploaded),
         "cover_uploaded": bool(cover)})
    return 0


# ---------------------------------------------------------------- main

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tt_operator",
        description="今日头条存稿 CLI（只存草稿，无正式发布功能）")
    sub = p.add_subparsers(dest="command", required=True)

    auth = sub.add_parser("auth", help="登录会话")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    auth_sub.add_parser("login", help="扫码登录，二维码存 TT_HOME/login-qr.png")
    auth_sub.add_parser("status", help="只读验证登录态")

    articles = sub.add_parser("articles", help="文章列表与数据")
    art_sub = articles.add_subparsers(dest="articles_command", required=True)
    lst = art_sub.add_parser("list")
    lst.add_argument("--status", default="all",
                     choices=["all", "draft", "published", "verifying",
                              "unpass"])
    lst.add_argument("--limit", type=int, default=20)

    show = art_sub.add_parser("show", help="只读回读单篇文章状态与正文结构")
    show.add_argument("--pgc-id", required=True)
    draft = sub.add_parser("draft", help="草稿")
    draft_sub = draft.add_subparsers(dest="draft_command", required=True)
    save = draft_sub.add_parser("save", help="存草稿（无 --confirm 只 dry-run）")
    save.add_argument("--title", required=True, help="2-30 字")
    save.add_argument("--content-file", required=True, help="Markdown 正文")
    save.add_argument("--cover", help="本地封面图")
    save.add_argument("--summary", default="", help="摘要")
    save.add_argument("--ad-type", type=int, default=None,
                      help="覆盖 article_ad_type（默认取 article/new）")
    save.add_argument("--cover-type", type=int, default=2,
                      help="draft_form_data coverType，默认 2")
    save.add_argument("--no-sign", action="store_true",
                      help="不带 _signature 直发（实测 7050，仅排查用）")
    save.add_argument("--direct", action="store_true",
                      help="直发 HTTP 而非浏览器桥（实测 7050，仅排查用）")
    save.add_argument("--confirm", action="store_true",
                      help="真正存草稿；不加只打印 dry-run 摘要")
    save.add_argument("--pgc-id", default="",
                      help="原地编辑已有文章/草稿的 pgc_id（不填=新建草稿）")
    save.add_argument("--save", type=int, default=0, choices=[0, 1],
                      help="0=存草稿（默认）；1=提交已发布文章的修改（须带 --pgc-id）")
    dl = draft_sub.add_parser("list", help="草稿列表")
    dl.add_argument("--limit", type=int, default=20)

    profile = sub.add_parser("profile", help="账号资料")
    prof_sub = profile.add_subparsers(dest="profile_command", required=True)
    prof_sub.add_parser("show", help="只读看当前名字/简介/头像")
    probe = prof_sub.add_parser("probe", help="只读探查后台页面结构")
    probe.add_argument("--url", default="/profile_v4/index",
                       help="后台页面路径")
    ep = prof_sub.add_parser("edit-probe", help="只读探查编辑弹窗")
    ep.add_argument("--field", default="name",
                    choices=["name", "description"])
    upd = prof_sub.add_parser("update", help="改名/简介/头像（无 --confirm 只 dry-run）")
    upd.add_argument("--name", help="新账号名")
    upd.add_argument("--name-candidates", default="",
                     help="逗号分隔的备选名，首选被占时依次试")
    upd.add_argument("--description", help="新简介")
    upd.add_argument("--avatar", help="本地头像图路径")
    upd.add_argument("--confirm", action="store_true",
                     help="真正提交；不加只打印 dry-run 摘要")

    debug = sub.add_parser("debug", help="只读诊断")
    debug_sub = debug.add_subparsers(dest="debug_command", required=True)
    debug_sub.add_parser("session", help="平台默认值与资料结构")
    return p


def main(argv=None, transport=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "auth" and args.auth_command == "login":
            return cmd_auth_login(args, transport=transport)
        if args.command == "auth" and args.auth_command == "status":
            return cmd_auth_status(args, transport=transport)
        if args.command == "articles" and getattr(args, "articles_command", "") == "show":
            return cmd_article_show(args, transport=transport)
        if args.command == "articles":
            return cmd_articles_list(args, transport=transport)
        if args.command == "draft" and args.draft_command == "save":
            return cmd_draft_save(args, transport=transport)
        if args.command == "draft" and args.draft_command == "list":
            args.status = "draft"
            return cmd_articles_list(args, transport=transport)
        if args.command == "profile" and args.profile_command == "show":
            return cmd_profile_show(args, transport=transport)
        if args.command == "profile" and args.profile_command == "probe":
            return cmd_profile_probe(args, transport=transport)
        if args.command == "profile" and args.profile_command == "edit-probe":
            return cmd_profile_edit_probe(args, transport=transport)
        if args.command == "profile" and args.profile_command == "update":
            return cmd_profile_update(args, transport=transport)
        if args.command == "debug":
            return cmd_debug_session(args, transport=transport)
        raise TTError("local", "未知命令")
    except TTError as e:
        print(json.dumps({"ok": False, "error_kind": e.kind,
                          "error_code": e.code, "error": str(e)},
                         ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
