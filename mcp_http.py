"""Stateless MCP endpoint. No mutable identity is shared between requests."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from itertools import product

import httpx
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

import library
import pending_drafts
from adapters import HandoffError, ask_api
from adapters.recall import ask, images
from adapters.protocol import INSTRUCTIONS, RecallMCP, register_tools


class McpEndpoint:
    def __init__(self, store, port):
        self.store = store
        self.servers = {}
        self.apps = {}
        self.origin = f"http://127.0.0.1:{port}"
        # Keep the SDK tool cache separate for each grant and explicit host opt-in.
        for grant, enabled in product(("read", "write"), (False, True)):
            server = RecallMCP(
                "Recall",
                host="127.0.0.1",
                port=port,
                instructions=INSTRUCTIONS,
                log_level="ERROR",
                stateless_http=True,
                json_response=True,
                max_request_body_size=65536,
            )
            register_tools(server, grant, self.backend, consult=self.consult if enabled else None,
                           draft_access=self.draft_access)
            self.servers[grant, enabled] = server
            self.apps[grant, enabled] = server.streamable_http_app()

    @asynccontextmanager
    async def lifespan(self, app):
        async with AsyncExitStack() as stack:
            for srv in self.servers.values():
                await stack.enter_async_context(srv.session_manager.run())
            yield

    async def consult(self, context, arguments):
        # Reuse the actual REST handler, including its binding and source checks.
        # ASGI transport is in-process, never follows a host-supplied URL or redirect.
        request = context.request_context.request
        scope = request.scope
        if not scope.get("recall_consult") or not scope["recall_actor"]["private"]:
            raise ask.AskError("unauthorized")
        body = ask.consult_payload(**arguments)

        authorization = request.headers["authorization"]

        async def recheck():
            try:
                current = await run_in_threadpool(
                    self.store.auth, authorization[7:], network=bool(scope.get("recall_network"))
                )
            except PermissionError:
                raise ask.AskError("unauthorized") from None
            original = scope["recall_actor"]
            if not current["private"] or any(
                current[k] != original[k] for k in ("id", "user", "project", "access")
            ):
                raise ask.AskError("unauthorized")
            return current

        async def forward(inner, receive, send):
            # Preserve the validated socket identity, never forwarded/proxy headers.
            inner.update(scope["recall_origin"])
            current = await recheck()
            if scope.get("recall_network"):
                inner.update(recall_network=True, recall_actor=current)
            await scope["recall_parent"](inner, receive, send)

        try:
            async with asyncio.timeout(ask.CONSULT_TIMEOUT), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=forward), base_url=self.origin, trust_env=False
            ) as client:
                response = await client.post(
                    "/v1/consult", json=body, headers={"Authorization": authorization},
                )
        except TimeoutError:
            raise ask.AskError("consult_timeout") from None
        if response.status_code != 200:
            raise ask.consult_error(response.status_code)
        # A network grant can expire or be removed while the queue is running.
        await recheck()
        return ask.checked(response.json(), body)

    def draft_access(self, context):
        actor = context.request_context.request.scope["recall_actor"]
        return self.store.capabilities(actor)["features"]

    def backend(self, context):
        actor = context.request_context.request.scope["recall_actor"]

        def route(path, body=None):
            if path == "capabilities":
                return self.store.capabilities(actor)
            if path == "ask":
                return ask_api.collect(self.store, actor, body)
            if path == "handoff":
                if actor["access"] not in ("read", "write") or not actor["private"]:
                    raise PermissionError()
                try:
                    import handoff
                except ModuleNotFoundError as exc:
                    if exc.name != "handoff":
                        raise
                    raise HandoffError("handoff_unavailable") from None
                return handoff.collect(self.store, actor, handoff.Request(**body))
            if path == "search":
                return {"items": self.store.search(actor, **body)}
            if path == "drafts/search":
                return pending_drafts.search(self.store, actor, **body)
            if path.startswith("drafts/") and path.endswith("/status"):
                uid = path.removeprefix("drafts/").removesuffix("/status")
                return pending_drafts.status(self.store, actor, uid)
            if path.startswith("drafts/"):
                return pending_drafts.read(self.store, actor, path.split("/", 1)[1])
            if path == "images/search":
                if actor["access"] not in ("read", "write") or not actor["private"]:
                    raise PermissionError()
                try:
                    import image_library
                except ModuleNotFoundError as exc:
                    if exc.name != "image_library":
                        raise
                    raise images.ImageSearchError("image_search_unavailable") from None
                return image_library.client_search(self.store, actor, body["query"], body["limit"])
            if path == "library/search":
                return library.search(self.store, actor, **body)
            if path.startswith("library/"):
                return library.read(self.store, actor, path.split("/")[1])
            if path.startswith("memories/"):
                return self.store.read(actor, path.split("/")[1])
            if path == "memories" and actor["access"] == "write":
                return self.store.save(actor, body)
            raise PermissionError("客户端未授权")

        return route

    async def __call__(self, scope, receive, send):
        headers = Headers(raw=scope["headers"])
        h = headers.get("authorization", "")
        try:
            if (len(headers.getlist("authorization")) != 1 or "x-api-key" in headers
                    or not h.startswith("Bearer ")):
                raise PermissionError()
            c = await run_in_threadpool(self.store.auth, h[7:], network=bool(scope.get("recall_network")))
            if scope.get("recall_network") and scope["recall_actor"]["id"] != c["id"]:
                raise PermissionError()
            if c["access"] not in ("read", "write"):
                raise PermissionError()
        except PermissionError:
            return await JSONResponse(
                {"detail": "需要有效的客户端凭证"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
        enabled = bool(c["private"]) and headers.getlist("x-recall-consult") == ["1"]
        # Starlette mutates app, path and route during dispatch. Leave the outer
        # request untouched and scope the opt-in to this one authenticated call.
        inner = dict(scope, recall_actor=c, path="/mcp", recall_consult=enabled)
        if enabled:
            inner["recall_parent"] = scope["app"]
            inner["recall_origin"] = {
                key: scope[key] for key in ("server", "client", "scheme") if key in scope
            }
        await self.apps[c["access"], enabled](inner, receive, send)
