"""Optional private IPv4 listener. Socket identity determines the API surface.

No incoming Host/Forwarded header can upgrade a request to a Studio session.
The same encoder, transactions and per-client authorization model serve both sockets.
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import re
import socket
import subprocess
from time import monotonic, time
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
import uvicorn


import web_portal

VERSION = "0.99.0-beta.1"
MAX_BYTES = 65536
PRIVATE = tuple(IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
ALLOWED = {
    "GET": re.compile(
        r"/(?:health|openapi\.json|v1/(?:device-kit\.zip|capabilities|manifest|dossier|learning/status|"
        r"(?:memories|library)/[0-9a-f]{32}|drafts/[0-9a-f]{32}(?:/status)?)|mcp/?)"
    ),
    "POST": re.compile(r"/(?:v1/(?:device/(?:connect|pair)|context(?:/start)?|learning(?:/activate|/device)?|ask|consult|handoff|search|classify|memories|(?:library|images|drafts)/search)|mcp/?)"),
    "DELETE": re.compile(r"/mcp/?"),
}
TOKEN = re.compile(r"rka_[a-zA-Z0-9_-]{44}")
HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


@dataclass(frozen=True)
class Network:
    address: str
    port: int
    clients: tuple[IPv4Network, ...]
    web: web_portal.WebAccess | None = None

    @property
    def url(self):
        return f"http://{self.address}:{self.port}"

    def permits(self, peer):
        try:
            ip = IPv4Address(peer)
            return any(ip in network for network in self.clients)
        except (ValueError, TypeError):
            return False

    @classmethod
    def load(cls, path):
        from vault import read_private

        data = json.loads(read_private(Path(path)))
        if not isinstance(data, dict) or set(data) not in (
            {"interface", "port", "clients"},
            {"interface", "port", "clients", "studio"},
        ):
            raise ValueError("请检查 HTTP 接口配置字段")
        port = data["port"]
        interface = data["interface"]
        if (
            type(port) != int
            or not 1024 <= port <= 65535
            or not isinstance(interface, str)
            or not re.fullmatch(r"en[0-9]{1,3}", interface)
        ):
            raise ValueError("需要指定实体局域网接口和有效端口")
        if not isinstance(data["clients"], list) or not 1 <= len(data["clients"]) <= 32:
            raise ValueError("请设置允许直连的局域网来源")
        if not all(isinstance(x, str) for x in data["clients"]):
            raise ValueError("请使用内网 IPv4 地址或 CIDR")
        ranges = tuple(IPv4Network(x) for x in data["clients"])
        if not all(any(r.subnet_of(network) for network in PRIVATE) for r in ranges):
            raise ValueError("直连来源仅支持私有局域网")
        addr = subprocess.check_output(
            ["/usr/sbin/ipconfig", "getifaddr", interface], text=True, timeout=4
        ).strip()
        if not any(IPv4Address(addr) in r for r in PRIVATE):
            raise ValueError("仅允许绑定内网 IPv4 地址")
        web = None
        if "studio" in data:
            web = web_portal.WebAccess.load(data["studio"], Path(path).parent.parent)
            if not any(IPv4Address(web.proxy) in network for network in ranges):
                raise ValueError("Studio 反代必须属于已获授权的局域网")
        return cls(addr, port, ranges, web)


def api_secret(headers):
    authorization = headers.getlist("authorization")
    keys = headers.getlist("x-api-key")
    if len(authorization) + len(keys) != 1:
        return None
    if authorization:
        scheme, space, key = authorization[0].partition(" ")
        if scheme.lower() != "bearer" or not space:
            return None
    else:
        key = keys[0]
    return key if TOKEN.fullmatch(key) else None


def origin_ok(headers):
    hosts = headers.getlist("host")
    origins = headers.getlist("origin")
    if (
        len(hosts) != 1
        or len(origins) > 1
        or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::\d{1,5})?", hosts[0])
    ):
        return False
    if headers.get("sec-fetch-site") == "cross-site":
        return False
    if not origins:
        return True
    try:
        parsed = urlsplit(origins[0])
        return (
            parsed.scheme in ("http", "https")
            and parsed.netloc.lower() == hosts[0].lower()
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


class Budget:
    """Bound calls per minute using the actual TCP peer or authorized client id."""

    def __init__(self):
        self.windows = OrderedDict()

    def take(self, key, limit):
        now = monotonic()
        start, count = self.windows.pop(key, (now, 0))
        if start + 60 <= now:
            start, count = now, 0
        self.windows[key] = (start, count + 1)
        if len(self.windows) > 2048:
            self.windows.popitem(last=False)
        return count < limit


def public_contract(app):
    """Generate a distinct OpenAPI contract with just allowed paths and their schemas."""
    source = app.openapi()
    paths = {}
    for path, methods in source["paths"].items():
        if not path.startswith("/v1/"):
            continue
        for method, spec in methods.items():
            test = path.replace("{uid}", "0" * 32)
            valid = ALLOWED.get(method.upper())
            if valid and valid.fullmatch(test):
                paths.setdefault(path, {})[method] = dict(
                    spec, security=[{"RecallBearer": []}, {"ApiKey": []}]
                )
    schemas = {}

    def refs(value):
        for name in re.findall(r"#/components/schemas/([a-zA-Z_0-9.-]+)", json.dumps(value)):
            if name not in schemas:
                schemas[name] = source["components"]["schemas"][name]
                refs(schemas[name])

    refs(paths)
    return dict(
        openapi=source["openapi"],
        info={"title": "EternityX HTTP API", "version": VERSION},
        paths=paths,
        components={
            "schemas": schemas,
            "securitySchemes": {
                "RecallBearer": {"type": "http", "scheme": "bearer"},
                "ApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
            },
        },
    )


class NetworkAPI:
    def __init__(self, app, store, local_port, network):
        self.app = app
        self.store = store
        self.network = network
        self.local = ("127.0.0.1", local_port)
        self.host = f"127.0.0.1:{local_port}".encode()
        self.contract = public_contract(app)
        self.budget = Budget()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        if scope.get("server") == self.local:
            return await self.app(scope, receive, send)

        async def answer(data, status=200, **headers):
            return await JSONResponse(data, status, headers={**HEADERS, **headers})(
                scope, receive, send
            )

        async def error(status, message):
            extra = {}
            if status == 401:
                extra["WWW-Authenticate"] = 'Bearer realm="Recall"'
            if status == 429:
                extra["Retry-After"] = "60"
            return await answer({"detail": message}, status, **extra)

        peer = (scope.get("client") or (None,))[0]
        if scope.get("server") != (self.network.address, self.network.port) or not self.network.permits(
            peer
        ):
            return await error(403, "未授权的直连来源")
        path = scope["path"]
        raw = scope.get("raw_path", b"")
        if self.network.web and (path in web_portal.STATIC or path == "/connect.md" or path.startswith("/studio/")):
            return await web_portal.browser(self, scope, receive, send, peer, Headers(scope=scope))
        rule = ALLOWED.get(scope["method"])
        if not rule or not rule.fullmatch(path) or raw != path.encode() or scope.get("root_path", ""):
            return await error(404, "接口不存在")
        headers = Headers(scope=scope)
        if not origin_ok(headers):
            return await error(403, "不接受跨站请求")
        if scope.get("query_string"):
            return await error(400, "请通过请求头提供 API Key，参数请使用 JSON 正文")
        if not self.budget.take(("ip", peer), 1200):
            return await error(429, "请求频率过高")
        if path == "/health":
            return await answer({"status": "ok"})
        key = api_secret(headers)
        if not key:
            return await error(401, "需要唯一、有效的 API Key")
        size = headers.get("content-length", "0")
        if (
            len(headers.getlist("content-length")) > 1
            or not re.fullmatch(r"[0-9]{1,9}", size)
            or int(size) > MAX_BYTES
            or "transfer-encoding" in headers
            or "content-encoding" in headers
        ):
            return await error(413, "请使用不超过 64 KiB 的非分块 JSON 请求")
        if (
            scope["method"] == "POST"
            and headers.get("content-type", "").partition(";")[0].lower().strip() != "application/json"
        ):
            return await error(415, "请设置 Content-Type 为 application/json")
        try:
            bootstrap = path in ("/v1/device-kit.zip", "/v1/device/connect")
            if path == "/v1/device/pair" or (path == "/v1/device-kit.zip" and key.startswith("rka_once_")):
                pair_id = self.app.state.device_pairing.check(key, download=bootstrap)
                actor = {"id": "pair-" + pair_id, "private": False}
            else:
                actor = await run_in_threadpool(self.store.auth, key, network=True, device=bootstrap)
        except PermissionError:
            return await error(401, "API Key 无效、已撤销或未获网络授权")
        if not self.budget.take(("client", actor["id"]), 240):
            return await error(429, "当前密钥请求频率过高")
        # Observe only the authenticated network boundary. Internal key checks,
        # Studio activity and rejected requests do not count as use.
        ok = False

        async def responded(message):
            nonlocal ok
            if message["type"] == "http.response.start":
                ok = 200 <= message["status"] < 300
            await send(message)
            if (ok and message["type"] == "http.response.body" and not message.get("more_body")
                    and actor["private"] and actor["access"] == "write"):
                ok = False
                from device_registry import note_success
                await run_in_threadpool(note_success, self.store, actor,
                                        "MCP" if path.rstrip("/") == "/mcp" else "HTTP", int(time()))

        if path == "/openapi.json":
            return await JSONResponse(self.contract, headers=HEADERS)(scope, receive, responded)

        # From here on keep only transport headers needed by the local JSON/MCP handlers.
        # The peer, origin and authorization were already checked. Do not trust forwarding headers.
        keep = {
            b"accept",
            b"content-type",
            b"content-length",
            b"mcp-session-id",
            b"x-recall-consult",
            b"mcp-protocol-version",
            b"last-event-id",
        }
        if path in ("/v1/learning", "/v1/learning/status", "/v1/learning/device"):
            keep.add(b"x-recall-learning-proof")
        if path in ("/v1/context", "/v1/learning/status"):
            keep.add(b"x-recall-activity")
        if path == "/v1/context":
            keep.add(b"x-recall-turn")
        clean = [(k, v) for k, v in scope["headers"] if k.lower() in keep]
        clean.extend([(b"host", self.host), (b"authorization", b"Bearer " + key.encode())])
        inner = {**scope, "headers": clean, "recall_network": True, "recall_actor": actor}
        return await self.app(inner, receive, responded)


def serve(app, store, local_port, network):
    """Pass two named sockets to one server. Never bind a wildcard interface."""
    if network.port == local_port and network.address == "127.0.0.1":
        raise ValueError("两个监听地址不可完全相同")
    gateway = NetworkAPI(app, store, local_port, network)
    opts = uvicorn.Config(
        gateway,
        proxy_headers=False,
        access_log=False,
        server_header=False,
        log_level="warning",
        ws="none",
        timeout_keep_alive=5,
        limit_concurrency=80,
    )
    with ExitStack() as resources:
        listeners = []
        for address in (gateway.local, (network.address, network.port)):
            sock = resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
            listeners.append(sock)
        uvicorn.Server(opts).run(sockets=listeners)
