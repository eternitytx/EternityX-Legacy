"""Browser-only control plane for one TLS origin. No API credential is a web login."""

from __future__ import annotations

from dataclasses import dataclass, field
from ipaddress import IPv4Address
from hashlib import sha256
from functools import lru_cache
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, FileResponse, Response

import web_accounts as accounts
from local_keys import identity
from image_features import MAX_MESSAGE
from web_access import (
    AlreadySet,
    Busy,
    Enrollment,
    LIFETIME,
    PasswordRule,
    read_state,
    save_password,
    verify_password,
)

COOKIE = "__Host-recall_studio"
SETUP_COOKIE = "__Host-recall_setup"
LOGIN_ROUTES = {
    "/studio/status",
    "/studio/setup-code",
    "/studio/verify-setup",
    "/studio/setup",
    "/studio/cancel-setup",
    "/studio/login",
    "/studio/member",
}
MAX_AGE = 12 * 3600
WEB_PREFIX = "Studio Web "
STATIC = {"/day.png": "day.png", "/night.png": "night.png",
          "/": "index.html", "/app.js": "app.js", "/base.css": "base.css", "/app.css": "app.css",
          "/branches.js": "branches.js", "/network.js": "network.js",
          "/workspace.js": "workspace.js", "/workspace.css": "workspace.css",
          "/agent.js": "agent.js", "/agent.css": "agent.css",
          "/automation.js": "automation.js", "/automation.css": "automation.css",
          "/devices.js": "devices.js",
          "/settings.js": "settings.js", "/settings.css": "settings.css",
          "/learning.js": "learning.js", "/learning.css": "learning.css",
          "/desk.js": "desk.js", "/desk.css": "desk.css",
          "/images.js": "images.js", "/images.css": "images.css",
          "/control.js": "control.js", "/control.css": "control.css"}
PUBLIC_FILES = Path(__file__).resolve().parent / "studio"
ROUTES = {
    "GET": re.compile(
        r"/studio/(?:chatgpt-helper|status|session|state|spaces|version|dossier|(?:provenance|history|record-history|context-preview|library)/[0-9a-f]{32}|library/[0-9a-f]{32}/attachment)"
    ),
    "POST": re.compile(
        r"/studio/(?:setup-code|verify-setup|setup|cancel-setup|login|member|password|logout|timeline|discovery|search|ask|classify|memories|library|switch|members|preferences|clients|devices|refine|agent|caretaker|images|startup|learning|automation|model-gateway)"
    ),
    "DELETE": re.compile(r"/studio/clients/[0-9a-f]{32}"),
}
REVIEW_ROUTES = {
    ("GET", "/studio/reviews"),
    ("POST", "/studio/reviews/resolve"),
    ("POST", "/studio/reviews/undo"),
}
WEB_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'",
}


@dataclass(frozen=True)
class WebAccess:
    origin: str
    proxy: str
    owner: str
    project: str
    root: Path = field(repr=False)
    challenges: accounts.Challenges = field(default_factory=accounts.Challenges, repr=False, compare=False)
    enrollment: Enrollment = field(default_factory=Enrollment, repr=False, compare=False)

    @classmethod
    def load(cls, settings, root):
        if not isinstance(settings, dict) or set(settings) != {"origin", "proxy"}:
            raise ValueError("请核对 Studio 反代来源")
        origin = settings["origin"]
        if not isinstance(origin, str) or not re.fullmatch(
            r"https://[a-z0-9-]+(?:\.[a-z0-9-]+)+(?::[0-9]{1,5})?", origin
        ):
            raise ValueError("Studio 仅接受明确的 HTTPS 域名和端口")
        if urlsplit(origin).port == 0:
            raise ValueError("无效端口")
        addr = str(IPv4Address(settings["proxy"]))
        if not addr == settings["proxy"]:
            raise ValueError("反代必须是单个 IPv4 地址")
        user, project = identity(root)
        read_state(root, user, project)
        return cls(origin, addr, user, project, root)

    def state(self):
        return read_state(self.root, self.owner, self.project)

    def label(self, record):
        if "salt" not in record:
            raise PermissionError()
        return WEB_PREFIX + "v2 " + record["salt"][:24]

    def accepts(self, peer, headers):
        return (
            peer == self.proxy
            and headers.getlist("host") == [self.origin[8:]]
            and headers.getlist("x-forwarded-proto") in ([], ["https"])
        )

    def issue(self, store, record):
        return store.issue(
            self.owner, self.project, self.label(record), "studio", True, False, MAX_AGE, register=False
        )

    def authenticate(self, store, session):
        if not isinstance(session, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{48}", session):
            raise PermissionError()
        personal = accounts.session_label(store, session, self.owner)
        actor = store.auth(session, web_label=personal or self.label(self.state()))
        if (not personal and actor["user"] != self.owner) or not actor["expires"] or actor["access"] != "studio":
            raise PermissionError()
        return actor


def access_reply(data, status=200):
    return JSONResponse(data, status_code=status, headers=WEB_HEADERS)


def clear_proof(response):
    response.delete_cookie(SETUP_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


def entry(access, store, path, proof, data):
    """Only signed devices can mint a code. Proof alone only authorizes the first password."""
    state = access.state()
    enrollment = access.enrollment
    pending = "public" in state
    if path == "/studio/status":
        mode = "login" if not pending else "setup" if enrollment.permitted(proof) else "verify"
        return access_reply({"mode": mode})
    if path == "/studio/cancel-setup":
        enrollment.discard(proof)
        return clear_proof(access_reply({"ok": True}))
    if path == "/studio/member":
        result = accounts.enrollment(access, store, data)
        if isinstance(result, dict):
            return access_reply(result)
        return member_session(access, store, *result)
    if path == "/studio/login":
        if set(data) != {"user", "password"} or not isinstance(data["user"], str) or not data["user"].strip():
            raise PermissionError()
        if data["user"] != access.owner:
            return member_session(access, store, accounts.login(
                store, access.owner, data["user"], data["password"]))
        verify_password(state, data["password"])
        return clear_proof(session_response(access, store, access.issue(store, state)))
    if not pending:
        raise AlreadySet()
    if path == "/studio/setup-code":
        code = enrollment.issue(state["public"], access.origin, data)
        return access_reply({"code": code})
    if path == "/studio/verify-setup":
        if set(data) != {"code"}:
            raise PermissionError()
        secret = enrollment.claim(data["code"])
        response = access_reply({"mode": "setup"})
        response.set_cookie(
            SETUP_COOKIE,
            secret,
            secure=True,
            httponly=True,
            samesite="strict",
            path="/",
            max_age=LIFETIME,
        )
        return response
    if (
        path != "/studio/setup"
        or not enrollment.permitted(proof)
        or set(data) != {"password", "confirm"}
    ):
        raise PermissionError()
    new = save_password(access.root, state, data["password"], data["confirm"])
    enrollment.close()
    return clear_proof(session_response(access, store, access.issue(store, new)))


def member_session(access, store, record, code=None):
    token = store.issue(record["user"], record["home"], accounts.label(record),
                        "studio", True, False, MAX_AGE, register=False)
    return clear_proof(session_response(access, store, token, code))


def session_response(access, store, token, code=None):
    actor = access.authenticate(store, token)
    data = {"session": actor["id"]}
    if code:
        data.update(user=actor["user"], recovery=code)
    reply = JSONResponse(data, headers=WEB_HEADERS)
    reply.set_cookie(
        COOKIE,
        token,
        secure=True,
        httponly=True,
        samesite="strict",
        path="/",
        max_age=max(1, int(actor["expires"] - time.time())),
    )
    return reply


def signed_out():
    reply = JSONResponse({"ok": True}, headers=WEB_HEADERS)
    reply.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return reply


@lru_cache(maxsize=1)
def _release_assets():
    """Pin only the public asset bytes to this immutable Studio release."""
    html = (PUBLIC_FILES / STATIC["/"]).read_bytes()
    assets = {}
    for path, name in STATIC.items():
        if name == "index.html":
            continue
        data = (PUBLIC_FILES / name).read_bytes()
        url = f"/studio/assets/{sha256(data).hexdigest()}/{name}"
        kind = {".css": "text/css", ".js": "text/javascript", ".png": "image/png"}[Path(name).suffix]
        assets[url] = (data, kind)
        html = html.replace(f'"{path}"'.encode(), f'"{url}"'.encode())
    return html, assets


async def browser(gateway, scope, receive, send, peer, headers):
    access = gateway.network.web
    path = scope["path"]
    method = scope["method"]

    async def reply(code, detail):
        response = JSONResponse({"detail": detail}, status_code=code, headers=WEB_HEADERS)
        await response(scope, receive, send)

    if (
        not access
        or not access.accepts(peer, headers)
        or scope.get("query_string")
        or scope.get("raw_path") != path.encode()
        or scope.get("root_path", "")
    ):
        return await reply(404, "接口不存在")
    if not gateway.budget.take(("web", peer), 2400):
        return await reply(429, "访问频繁，请稍后再试")
    if path == "/connect.md" and method in ("GET", "HEAD"):
        from device_guide import instructions
        data = instructions(access.origin).encode()
        return await Response(data if method == "GET" else b"", media_type="text/markdown",
                              headers={**WEB_HEADERS, "Content-Length": str(len(data))})(scope, receive, send)
    if method in ("GET", "HEAD") and (path == "/" or path.startswith("/studio/assets/")):
        html, assets = _release_assets()
        if path == "/":
            data, kind, policy = html, "text/html", "no-store"
        elif path in assets:
            data, kind = assets[path]
            policy = "private, max-age=31536000, immutable"
        else:
            return await reply(404, "接口不存在")
        response_headers = {**WEB_HEADERS, "Cache-Control": policy, "Content-Length": str(len(data))}
        return await Response(data if method == "GET" else b"", media_type=kind,
                              headers=response_headers)(scope, receive, send)
    if path in STATIC and method in ("GET", "HEAD"):
        return await FileResponse(PUBLIC_FILES / STATIC[path], headers=WEB_HEADERS)(
            scope, receive, send
        )
    if path == "/studio/chatgpt-bridge" and method == "POST":
        # Native helper only. Browser sessions cannot claim or complete a handoff.
        import chatgpt_login
        if (any(h in headers for h in ("cookie","origin","sec-fetch-site","authorization","transfer-encoding","content-encoding"))
                or headers.getlist("content-type") != ["application/json"]
                or len(headers.getlist("content-length"))!=1
                or not re.fullmatch(r"[0-9]{1,5}",headers["content-length"])
                or not 1<=int(headers["content-length"])<=16384
                or not gateway.budget.take(("bridge",peer),30)):
            return await reply(403,"无效请求")
        try:
            result=chatgpt_login.bridge(await Request(scope,receive).json())
        except (ValueError,RecursionError,chatgpt_login.Problem):
            return await reply(400,"无效或过期的授权")
        return await JSONResponse(result,headers=WEB_HEADERS)(scope,receive,send)
    rule = ROUTES.get(method)
    if not rule or not (rule.fullmatch(path) or (method, path) in REVIEW_ROUTES):
        return await reply(404, "接口不存在")
    if "authorization" in headers or "x-api-key" in headers:
        return await reply(401, "请使用独立的管理登录")
    if path not in LOGIN_ROUTES and "cookie" not in headers:
        return await reply(401, "请先登录 EternityX Studio。")
    origins = headers.getlist("origin")
    if (
        (origins != [access.origin] and not (method == "GET" and not origins))
        or headers.getlist("sec-fetch-site") not in ([], ["same-origin"])
        or headers.getlist("x-recall-studio") != ["1"]
    ):
        return await reply(403, "仅允许当前管理页面访问")
    length = headers.get("content-length", "0")
    if (
        not re.fullmatch(r"[0-9]{1,6}", length)
        or len(headers.getlist("content-length")) > 1
        # Passwords use the ordinary JSON request budget, with no character limit or truncation.
        or int(length)
        > (
            MAX_MESSAGE
            if path == "/studio/images"
            else 1024
            if path in LOGIN_ROUTES and path not in {"/studio/setup", "/studio/login", "/studio/member"}
            else 65536
        )
        or "transfer-encoding" in headers
        or "content-encoding" in headers
    ):
        return await reply(413, "请求过大或编码不受支持")
    if method == "POST" and (
        len(headers.getlist("content-type")) != 1
        or headers.get("content-type", "").split(";")[0].lower().strip() != "application/json"
    ):
        return await reply(415, "请使用 JSON 格式")
    request = Request(scope, receive)
    if path in LOGIN_ROUTES:
        if method == "POST" and not gateway.budget.take(("signin", path, peer), 15):
            return await reply(429, "尝试过多，请等待一分钟再试。")
        data = {}
        try:
            data = await request.json() if method == "POST" else {}
            if not isinstance(data, dict):
                raise PermissionError()
            response = await run_in_threadpool(
                entry, access, gateway.store, path, request.cookies.get(SETUP_COOKIE), data
            )
        except AlreadySet:
            response = clear_proof(access_reply({"detail": "管理口令已设置，请使用口令登录。"}, 409))
        except Busy:
            return await reply(429, "正在处理其他请求，请稍后重试。")
        except PasswordRule as e:
            return await reply(422, str(e))
        except (ValueError, PermissionError, RecursionError):
            if path == "/studio/login":
                return await reply(401, "账号或口令不正确，请重新输入。")
            if path == "/studio/member":
                return await reply(401, "未能验证本人身份。请检查安装凭据或恢复码，已开通的账号请直接登录。")
            if path == "/studio/setup":
                return await reply(401, "验证已失效，请获取新的首次设置码。")
            return await reply(401, "首次设置码无效或已过期，请重新获取。")
        except OSError:
            return await reply(503, "暂时无法读取或保存管理设置，请稍后刷新重试。")
        return await response(scope, receive, send)
    try:
        session = request.cookies.get(COOKIE)
        actor = await run_in_threadpool(access.authenticate, gateway.store, session)
    except PermissionError:
        return await reply(401, "请先登录 EternityX Studio。")
    if path == "/studio/session":
        return await JSONResponse({"session": actor["id"]}, headers=WEB_HEADERS)(scope, receive, send)
    if headers.getlist("x-recall-session") != [actor["id"]]:
        return await reply(401, "会话已切换，请刷新后再操作。")
    if not gateway.budget.take(("web-client", actor["id"]), 360):
        return await reply(429, "操作频繁，请稍后再试")
    if path == "/studio/chatgpt-helper":
        if actor["user"]!=access.owner or not actor["private"]:
            return await reply(403,"仅服务所有者可下载。")
        kit=access.root/"bin"/"RecallLogin.zip"
        if not kit.is_file() or kit.is_symlink():
            return await reply(404,"此服务器尚未提供 macOS 登录助手。")
        return await FileResponse(kit,filename="RecallLogin.zip",media_type="application/zip",
                                  headers=WEB_HEADERS)(scope,receive,send)
    if path == "/studio/password":
        if not gateway.budget.take(("password", actor["user"]), 6):
            return await reply(429, "尝试过多，请稍后重试。")
        try:
            updated = await run_in_threadpool(
                accounts.change, gateway.store, access, actor, await request.json())
            response = await run_in_threadpool(member_session, access, gateway.store, *updated)
        except Busy:
            return await reply(429, "正在处理其他请求，请稍后重试。")
        except PasswordRule as exc:
            return await reply(422, str(exc))
        except (ValueError, PermissionError, RecursionError):
            return await reply(403, "无法修改个人口令，请核对当前口令。")
        return await response(scope, receive, send)
    # Browser commands use a fixed internal map. The public REST/MCP routes never consume cookies.
    target = "/v1" + (
        path[7:] if path in ("/studio/classify", "/studio/memories", "/studio/search", "/studio/ask") else path
    )
    clean = [
        (k, v)
        for k, v in scope["headers"]
        if k.lower() in {b"accept", b"content-length", b"content-type"}
    ]
    clean.append((b"host", gateway.host))
    inner = {
        **scope,
        "path": target,
        "raw_path": target.encode(),
        "headers": clean,
        "recall_web": access,
        "recall_actor": actor,
    }
    return await gateway.app(inner, receive, send)
