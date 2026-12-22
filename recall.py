"""Local Recall server and operator CLI."""

import runtime_config
import argparse
import json
import os
import webbrowser
from pathlib import Path
from typing import Literal

import uvicorn
import dossier
import handoff
import project_discovery
from adapters import ask_api
from adapters.recall.ask import AskError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field
from starlette.routing import Route

import http_api
import web_portal
import spaces
from file_guard import configured
import library
import pending_drafts
from adapters.recall.drafts import DraftError
from assist import Assistant
import studio_agent
import session_context
import studio_images
import image_features
import image_library
import keeper
import learn_api
import automation_api
from mcp_http import McpEndpoint
from memory import Encoder, Store
from snapshots import backup, restore

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("RECALL_HOME", runtime_config.root() / "data"))
MODEL = Path(os.environ.get("RECALL_MODEL", runtime_config.profile() / "models/bge-small-zh-v1.5-f16.gguf"))
PORT = int(os.environ.get("RECALL_PORT", 19745))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Note(Strict):
    record: dossier.Record | None = None
    id: str = ""
    title: str = Field(min_length=1, max_length=100)
    body: str = Field(min_length=1, max_length=4000)
    status: Literal["active", "draft", "archived"] = "active"
    kind: Literal["fact", "decision", "preference", "experience", "event", "entity"] = "fact"
    scope: Literal["private", "shared", "auto"] = "private"
    event_id: str = Field(default="", max_length=256)
    session: str = Field(default="", max_length=256)
    related: list[str] = Field(default_factory=list, max_length=20)
    revision: int = 0
    restore: int = 0


class Ask(Strict):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=20)


class MemoryQuery(Ask):
    branch: str = Field(default="", max_length=120)


class DraftQuery(Strict):
    query: str = Field(max_length=2000, description="关键词。明确传空字符串列出本人待审草稿。")
    limit: int = Field(default=5, ge=1, le=20)
    cursor: str = Field(default="", max_length=35)


class Browse(Strict):
    query: str = Field(default="", max_length=2000)
    category: str = Field(default="", max_length=80)
    sealed: bool = False
    topic: str = Field(default="", max_length=48)
    subtopic: str = Field(default="", max_length=48)
    month: str = Field(default="", pattern=r"^(?:[0-9]{4}-[0-9]{2}|undated)?$")
    day: str = Field(default="", pattern=r"^(?:[0-9]{4}-[0-9]{2}-[0-9]{2})?$")
    lane: Literal["", "library", "review", "prior", "asset", "pointer"] = ""
    page: int = Field(default=0, ge=0, le=10000)
    limit: int = Field(default=10, ge=1, le=25)


class Grant(Strict):
    client: str
    network: bool = False
    access: Literal["read", "write"] = "read"
    private: bool = False
    auto: bool = False


class Switch(Strict):
    project: str
    create: bool = False


class Member(Strict):
    user: str
    remove: bool = False


class Refine(Strict):
    text: str = Field(min_length=1, max_length=2000)
    consent: bool
    model: str
    host: str
    source: studio_agent.NoteRef | None = None
    title: str = Field(default="", max_length=100)
    topic: str = Field(default="", max_length=80)
    branch: str = Field(default="", max_length=120)
    evidence: str = Field(default="", max_length=300)


class PersonalLogin(Strict):
    password: str
    confirm: str


class Ticket(Strict):
    ticket: str


class Pref(Strict):
    theme: Literal["a", "b"]
    mode: Literal["light", "dark", "system"]
    view: int = Field(ge=0, le=2)


def app_for(store, port, network=None, *, agent_providers=None):
    configured()
    mcp = McpEndpoint(store, port)
    assist = Assistant.config()
    app = FastAPI(
        lifespan=mcp.lifespan,
        title="Recall · Harness API",
        version=http_api.VERSION,
        docs_url=None,
        redoc_url=None,
    )

    @app.middleware("http")
    async def local(req: Request, next_handler):
        host = req.headers.get("host", "")
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}", "testserver"}
        forward = os.getenv("RECALL_FORWARD_PORT", "")
        if forward.isascii() and forward.isdecimal() and len(forward) <= 5 and 1024 <= int(forward) <= 65535:
            hosts.update({f"127.0.0.1:{forward}", f"localhost:{forward}"})
        if host not in hosts or req.headers.get("origin", "http://" + host) != "http://" + host:
            return JSONResponse({"detail": "仅允许本机同源请求"}, 403)
        if (
            not req.headers.get("content-length", "0").isdigit()
            or len(req.headers.get("content-length", "0")) > 8
            or int(req.headers.get("content-length", "0"))
            > (image_features.MAX_MESSAGE if req.url.path == "/v1/studio/images" else 65536)
            or "transfer-encoding" in req.headers
        ):
            return JSONResponse({"detail": "请求过大"}, 413)
        r = await next_handler(req)
        r.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
            }
        )
        if req.scope.get("recall_web"):
            r.headers.update(web_portal.WEB_HEADERS)
        return r

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        return JSONResponse({"detail": str(exc)}, 400)

    @app.exception_handler(PermissionError)
    async def denied(req, exc):
        return JSONResponse({"detail": str(exc)}, 403)

    bearer = HTTPBearer(auto_error=False, scheme_name="RecallBearer")

    @app.exception_handler(RequestValidationError)
    async def validation(req, exc):
        # Default validation messages include input values. Do not echo credentials or notes.
        return JSONResponse({"detail": "请检查字段名称、类型、内容长度和取值范围"}, 422)

    def actor(request: Request, authorization: HTTPAuthorizationCredentials | None = Depends(bearer)):
        if request.scope.get("recall_network") or request.scope.get("recall_web"):
            return request.scope["recall_actor"]
        if not authorization or authorization.scheme.lower() != "bearer":
            raise HTTPException(401, "需要凭证", headers={"WWW-Authenticate": "Bearer"})
        return store.auth(authorization.credentials)

    def admin(c=Depends(actor)):
        if c["access"] != "studio":
            raise PermissionError("仅限管理界面")
        return c

    @app.get("/health")
    def health():
        return {
            "service": "Recall",
            "version": http_api.VERSION,
            "dimensions": store.encoder.dims,
            "instance": os.getenv("RECALL_INSTANCE", ""),
        }

    @app.get("/v1/manifest")
    def manifest(request: Request):
        return {
            "name": "Recall",
            "api_version": 1,
            "auth": "bearer",
            "api_key_headers": ["Authorization: Bearer", "X-API-Key"]
            if request.scope.get("recall_network")
            else ["Authorization: Bearer"],
            "discovery": "/v1/capabilities",
            "openapi": "/openapi.json",
            "mcp": {"transport": "streamable-http", "url": "/mcp", "stateless": True},
            "operations": {
                "before_turn": "POST /v1/context",
                "session_start": "POST /v1/context/start",
                "learn": "POST /v1/learning",
                "search": "POST /v1/search",
                "read": "GET /v1/memories/{uid}",
                "draft_search": "POST /v1/drafts/search",
                "draft_read": "GET /v1/drafts/{uid}",
                "draft_status": "GET /v1/drafts/{uid}/status",
                "library_search": "POST /v1/library/search",
                "image_search": "POST /v1/images/search",
                "library_read": "GET /v1/library/{uid}",
                "write": "POST /v1/memories",
                "classify": "POST /v1/classify",
                "dossier": "GET /v1/dossier",
                "ask": "POST /v1/ask",
                "consult": "POST /v1/consult",
                "handoff": "POST /v1/handoff",
            },
            "local": {"mcp": "stdio", "events": "recall-events/1"},
            "max_request_bytes": 65536,
        }

    @app.post("/v1/login")
    def login(p: Ticket):
        c = store.auth(p.ticket, True)
        review = c["client"] == image_library.REVIEW
        return {
            "token": store.issue(
                c["user"],
                c["project"],
                image_library.REVIEW if review else "Studio",
                "studio",
                True,
                False,
                900 if review else 12 * 3600,
                register=False,
            )
        }

    @app.get("/v1/capabilities")
    def capabilities(c=Depends(actor)):
        return store.capabilities(c)

    @app.post("/v1/studio/logout")
    def logout(request: Request, c=Depends(admin)):
        with store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (c["id"],))
        if request.scope.get("recall_web"):
            return web_portal.signed_out()
        return {"ok": True}

    @app.get("/v1/dossier")
    def project_records(c=Depends(actor)):
        return dossier.current(store, c)

    @app.get("/v1/studio/dossier")
    def personal_records(c=Depends(admin)):
        return dossier.current(store, c)

    @app.post("/v1/studio/discovery")
    def discover_projects(p: project_discovery.Action, c=Depends(admin)):
        result = project_discovery.manage(
            store, c, p, queue.providers_for((c["project"], c["user"])), queue=queue
        )
        if p.op == "brief_on":
            queue.wake[True].set()
        return result

    @app.post("/v1/studio/timeline")
    def project_timeline(p: dossier.TimelineQuery, c=Depends(admin)):
        return dossier.timeline(store, c, p)

    @app.post("/v1/search")
    def search(p: MemoryQuery, c=Depends(actor)):
        return {"items": store.search(c, p.query, p.limit, branch=p.branch)}

    @app.post("/v1/ask", response_model=ask_api.LocalAnswer)
    def local_answer(p: ask_api.LocalQuestion, c=Depends(actor)):
        """Read authorized local sources without cloud inference or writes."""
        try:
            return keeper.local(store, c, p)
        except AskError as exc:
            code = str(exc)
            status = {"invalid_ask": 422, "unauthorized": 403, "ask_unavailable": 503}
            raise HTTPException(status.get(code, 500), code) from None

    @app.post("/v1/handoff")
    def topic_handoff(p: handoff.Request, c=Depends(actor)):
        return handoff.collect(store, c, p)

    @app.post("/v1/context/start")
    def initial_context(p: session_context.Empty, c=Depends(actor)):
        return session_context.collect(store, c)

    @app.post("/v1/studio/startup")
    def manage_context(p: session_context.Command, c=Depends(admin)):
        return session_context.manage(store, c, p)

    @app.post("/v1/context")
    def context(p: MemoryQuery, request: Request, c=Depends(actor)):
        import automatic_lookup
        import time

        started = time.monotonic()
        headers = request.headers.getlist("x-recall-turn")
        receipt = {"signed": headers[0]} if len(headers) == 1 and len(headers[0]) <= 240 else None
        result = store.context(c, p.query, min(4, p.limit), branch=p.branch, receipt=receipt)
        result = automatic_lookup.refine(queue, c, p.query, p.branch, min(4, p.limit), result, receipt, started)
        automation_api.observe(store, c, request, query=p.query, items=result['items'])
        return result

    @app.post("/v1/classify")
    def classify(p: Note, c=Depends(actor)):
        return store.classify(c, p.model_dump())

    @app.post("/v1/memories")
    def write(p: Note, c=Depends(actor)):
        return store.save(c, p.model_dump())

    @app.get("/v1/memories/{uid}")
    def get_note(uid: str, c=Depends(actor)):
        try:
            return store.read(c, uid)
        except LookupError:
            raise HTTPException(404, "没有可读取的记忆")

    @app.post("/v1/drafts/search")
    def search_drafts(p: DraftQuery, c=Depends(actor)):
        """List or search pending private notes, only for the caller's paired Codex."""
        try:
            return pending_drafts.search(store, c, **p.model_dump())
        except DraftError:
            raise HTTPException(409, "待审草稿或查询条件已变化，请从第一页重新检索。") from None

    @app.get("/v1/drafts/{uid}")
    def read_draft(uid: str, c=Depends(actor)):
        """Resolve a receipt only while its private draft is still pending."""
        try:
            return pending_drafts.read(store, c, uid)
        except LookupError:
            raise HTTPException(404, "没有可读取的待审草稿") from None

    @app.get("/v1/drafts/{uid}/status")
    def draft_status(uid: str, c=Depends(actor)):
        """Check a private receipt without returning the original draft or evidence."""
        try:
            return pending_drafts.status(store, c, uid)
        except LookupError:
            raise HTTPException(404, "没有可读取的审核回执") from None

    @app.post("/v1/library/search")
    def search_documents(p: Ask, c=Depends(actor)):
        return library.search(store, c, **p.model_dump())

    @app.get("/v1/library/{uid}")
    def read_document(uid: str, c=Depends(actor)):
        try:
            return library.read(store, c, uid)
        except LookupError:
            raise HTTPException(404, "没有可读取的资料")

    @app.post("/v1/studio/library")
    def browse_documents(p: Browse, c=Depends(admin)):
        return library.search(store, c, admin=True, **p.model_dump())

    @app.get("/v1/studio/library/{uid}")
    def private_document(uid: str, c=Depends(admin)):
        try:
            return library.read(store, c, uid, admin=True)
        except LookupError:
            raise HTTPException(404, "没有可读取的资料")

    @app.get("/v1/studio/library/{uid}/attachment")
    def image_file(uid: str, c=Depends(admin)):
        try:
            mime, data = library.asset(store, c, uid)
        except LookupError:
            raise HTTPException(404, "没有可读取的附件")
        ext = "jpg" if mime == "image/jpeg" else "png"
        return Response(
            data,
            media_type=mime,
            headers={"Content-Disposition": f'attachment; filename="recall-{uid}.{ext}"'},
        )

    @app.get("/v1/studio/provenance/{uid}")
    def source_details(uid: str, c=Depends(admin)):
        return {"items": library.provenance(store, c, uid)}

    @app.get("/v1/studio/spaces")
    def spaces_list(c=Depends(admin)):
        return spaces.info(store, c)

    @app.post("/v1/studio/members")
    def modify_member(p: Member, c=Depends(admin)):
        return spaces.membership(store, c, p.user, p.remove)

    @app.post("/v1/studio/switch")
    def workspace(request: Request, p: Switch, c=Depends(admin)):
        web = request.scope.get("recall_web")
        result = spaces.switch(store, c, p.project, p.create, web=bool(web))
        if web:
            return web_portal.session_response(web, store, result["token"])
        return result

    @app.get("/v1/studio/version")
    def version(c=Depends(admin)):
        with store.db() as db:
            db.execute("BEGIN")
            return {"version": store.version(db, c)}

    @app.get("/v1/studio/state")
    def state(c=Depends(admin)):
        local_login = False
        if network and network.web and c["client"] == "Studio":
            with store.db() as db:
                local_login = bool(web_accounts.local_eligible(db, network.web.owner, c))
        return {
            "can_open_login": local_login,
            **store.state(c),
            "personal_login": bool(network and network.web and c["user"] != network.web.owner
                                   and c["client"].startswith("Studio Web member ")),
            "assistant": assist.describe() if assist else None,
            "network_url": (network.web.origin if network.web else network.url) if network else None,
        }

    import studio_reviews

    studio_reviews.mount(app, store, admin)

    @app.post("/v1/studio/refine")
    def refine(p: Refine, c=Depends(admin)):
        if not assist or not p.consent or assist.describe() != {"host": p.host, "model": p.model}:
            raise PermissionError("模型未配置、已更改或未授权本次发送")
        studio_agent.check_refine(store, c, p)
        result = assist.refine(p.text)
        studio_agent.check_refine(store, c, p)
        return result

    @app.get("/v1/studio/context-preview/{call_id}")
    def preview_context(call_id: str, c=Depends(admin)):
        import context_preview

        try:
            return context_preview.preview(store, c, call_id)
        except LookupError:
            raise HTTPException(404, "没有可读取的召回记录") from None

    @app.get("/v1/studio/record-history/{uid}")
    def project_revisions(uid: str, c=Depends(admin)):
        try:
            return dossier.record_history(store, c, uid)
        except LookupError:
            raise HTTPException(404, "没有可读取的项目档案") from None

    @app.get("/v1/studio/history/{uid}")
    def revisions(uid: str, c=Depends(admin)):
        with store.db() as db:
            rows = db.execute(
                """SELECT r.record,r.actor FROM revisions r JOIN notes n ON r.note=n.id
              WHERE n.id=? AND n.owner=? AND n.project=? ORDER BY r.revision DESC""",
                (uid, c["user"], c["project"]),
            )
            return [dict(store.public(json.loads(r[0]), c), actor=r[1]) for r in rows]

    queue = studio_agent.mount(app, store, admin, assist, providers=agent_providers)
    store._catalog_queue = queue
    keeper.mount(app, queue, actor, admin)
    learn_api.mount(app, queue, actor, admin)
    automation_api.mount(app, queue, admin)
    import device_api

    device_api.mount(app, store, admin, network, port)
    if network and network.web:
        import web_accounts

        with store.db() as db:
            db.executescript(web_accounts.SCHEMA)

        @app.post("/v1/studio/open-login")
        def open_login(p: PersonalLogin, request: Request, c=Depends(admin)):
            def eligible(db):
                return web_accounts.local_eligible(db, network.web.owner, c)

            with store.db() as db:
                if request.scope.get("recall_web") or request.scope.get("recall_network") or not eligible(db):
                    raise PermissionError("请从本人尚未开通登录的本机私人空间操作。")
            try:
                record, code = web_accounts.save(store, c["user"], c["project"], p.model_dump(), None, eligible)
            except web_portal.Busy:
                raise HTTPException(429, "正在处理其他请求，请稍后重试。") from None
            return dict(user=record["user"], recovery=code)
    studio_images.mount(app, queue, actor, admin)

    @app.post("/v1/studio/preferences")
    def prefs(p: Pref, c=Depends(admin)):
        with store.db(True) as db:
            db.execute(
                "INSERT OR REPLACE INTO prefs VALUES(?,?,?)",
                (c["user"], c["project"], p.model_dump_json()),
            )
        return p

    @app.post("/v1/studio/clients")
    def grant(request: Request, p: Grant, c=Depends(admin)):
        if request.scope.get("recall_web") and not p.network:
            raise PermissionError("外网管理仅签发 HTTP API 密钥")
        if p.network and not network:
            raise ValueError("尚未启用网络 API")
        if p.access == "write" and not p.private:
            raise ValueError("写入需要个人草稿空间")
        if p.auto and p.access != "write":
            raise ValueError("只读客户端无法自动共享")
        return {
            "token": store.issue(
                c["user"],
                c["project"],
                p.client,
                p.access,
                p.private,
                p.auto,
                register=False,
                network=p.network,
            )
        }

    @app.delete("/v1/studio/clients/{uid}")
    def revoke(uid: str, c=Depends(admin)):
        with store.db(True) as db:
            result = db.execute(
                """DELETE FROM clients WHERE id=? AND user=? AND project=? AND access IN ('read','write')
                   AND id NOT IN (SELECT id FROM device_keys UNION ALL SELECT client FROM device_clients)""",
                (uid, c["user"], c["project"]),
            )
            return {"revoked": bool(result.rowcount)}

    app.router.routes.extend(
        [Route(path, endpoint=mcp, methods=["GET", "POST", "DELETE"]) for path in ["/mcp", "/mcp/"]]
    )
    app.mount("/", StaticFiles(directory=HERE / "studio", html=True), name="studio")
    return app


def open_studio(store, user, project, port, launch=True):
    from contextlib import closing
    from http.client import HTTPConnection

    url = f"http://127.0.0.1:{port}/"
    # Only the local listener may approve opening Studio. Never follow a
    # redirect or send this probe through a system-configured HTTP proxy.
    with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as connection:
        connection.request("GET", "/health")
        with connection.getresponse() as response:
            if response.status != 200:
                raise RuntimeError("未找到 Recall")
            health = json.loads(response.read(65536))
    if not isinstance(health, dict) or health.get("service") != "Recall":
        raise RuntimeError("未找到 Recall")
    expected = os.environ.get("RECALL_INSTANCE")
    if expected and health.get("instance") != expected:
        raise RuntimeError("本机 Recall 实例已变化，请重新打开")
    ticket = store.issue(user, project, "Studio", "ticket", True, False, 120)
    if launch:
        webbrowser.open(url + "#" + ticket)
    else:
        print(ticket)


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser()
    p.add_argument(
        "command",
        choices=["serve", "open", "ticket", "issue", "backup", "export", "restore", "reindex"],
    )
    operator = os.environ.get("RECALL_OPERATOR")
    user = os.getenv("RECALL_OWNER") or "owner"
    project = os.getenv("RECALL_PROJECT") or "Recall"
    if not operator and HOME == runtime_config.root() / "data" and (runtime_config.root() / "config/studio.json").is_file():
        operator = runtime_config.root()
    if operator:
        from local_keys import identity

        user, project = identity(Path(operator))
    p.add_argument("--project", default=project)
    p.add_argument("--user", default=user)
    p.add_argument("--client", default="external")
    p.add_argument("--private", action="store_true")
    p.add_argument("--write", action="store_true")
    p.add_argument("--out", type=Path)
    p.add_argument("--snapshot", type=Path)
    a = p.parse_args()
    if a.command == "restore":
        if not a.out or not a.snapshot:
            p.error("请指定 --snapshot 和全新的 --out 目录")
        print(json.dumps(restore(a.snapshot, a.out, Encoder(MODEL))))
        return
    if a.command == "serve":
        if not MODEL.is_file():
            p.error("请用 RECALL_MODEL 指定本地 BGE GGUF 文件")
        if HOME == runtime_config.root() / "data":
            runtime_config.prepare(a.user, a.project)
        store = Store(HOME, Encoder(MODEL))
        net_file = os.environ.get("RECALL_HTTP_CONFIG")
        if net_file:
            network = http_api.Network.load(net_file)
            http_api.serve(app_for(store, PORT, network), store, PORT, network)
        else:
            uvicorn.run(
                app_for(store, PORT),
                host="0.0.0.0" if os.getenv("RECALL_CONTAINER") == "1" else "127.0.0.1",
                port=PORT,
                proxy_headers=False,
                access_log=False,
                log_level="warning",
            )
        return
    if a.command == "reindex":
        Store(HOME, Encoder(MODEL)).reindex(True)
        return
    store = Store(HOME, None)
    if a.command in ("open", "ticket"):
        open_studio(store, a.user, a.project, PORT, a.command == "open")
    elif not a.out:
        p.error("--out 必填，请使用新路径")
    elif a.command == "issue":
        if a.write and not a.private:
            p.error("写入必须显式授权 --private")
        with a.out.open("x") as f:
            token = store.issue(a.user, a.project, a.client, "write" if a.write else "read", a.private)
            json.dump(dict(url=f"http://127.0.0.1:{PORT}", token=token, capture="off"), f)
    elif a.command == "backup":
        print(json.dumps(backup(store, a.out)))
    elif a.command == "export":
        a.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        with store.db() as db:
            records = store.visible(
                db, dict(user=a.user, project=a.project, private=True, access="studio")
            )
        (a.out / "memories.json").write_text(
            json.dumps(list(records.values()), ensure_ascii=False, indent=2)
        )
        for n in records.values():
            (a.out / (n["id"] + ".md")).write_text(
                "# "
                + n["title"]
                + "\n\n"
                + n["body"]
                + "\n\n"
                + n["client"]
                + " · "
                + n["updated"]
                + " · v"
                + str(n["revision"])
                + "\n"
            )


if __name__ == "__main__":
    main()
