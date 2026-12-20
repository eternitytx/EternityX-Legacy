"""Exercise real host transports against a synthetic, binding-gated consult handler."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace
from ipaddress import IPv4Network
from unittest.mock import patch

import httpx
from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from http_api import Network, NetworkAPI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError

from adapters import Recall, ask_api
from adapters.bridge import handle
from adapters.recall import ask
from connect import doctor, provision
from recall import app_for
from test_project_draft import HostLab, ROOT


QUERY = dict(query="桦木测试了吗", topic="桦木", branch="feature/check", limit=1)
APPROVED = dict(QUERY, depth="deep", consent=True)
ANSWER = dict(
    answer="周三测试通过", steps=["测试替身"], needs_review=True,
    sources=[dict(id="a"*32, revision=1, title="桦木", excerpt="周三测试通过", client="Fixture",
                  topic="桦木", branch=QUERY["branch"], scope="private", kind="event", stage="tested")],
)
INVALID = [
    dict(consent=False), dict(consent=1), dict(consent="true"), dict(depth=None),
    dict(depth="cloud"), dict(depth=""), dict(query="仅本地：hidden"), dict(topic=""),
    dict(branch="token=hidden"), dict(limit=True), dict(sources=["hidden"]), dict(model="hidden"),
    dict(project="hidden"), dict(owner="hidden"), dict(url="hidden"), dict(messages=[]),
]


class ConsultTests(HostLab):
    def setUp(self):
        self.calls = []
        self.permitted = True

        def fixture(store, port):
            app = app_for(store, port)
            # Never touch a real provider, even after the integration route lands.
            app.router.routes[:] = [r for r in app.routes if r.path != "/v1/consult"]

            @app.post("/v1/consult", response_model=ask_api.LocalAnswer)
            def consult(request: Request, p: ask_api.ConsultQuestion):
                actor = store.auth(request.headers["authorization"].removeprefix("Bearer "))
                self.calls.append((actor["client"], p.model_dump(exclude_unset=True)))
                if not actor["private"] or not self.permitted:
                    raise HTTPException(403, "hidden")
                return ANSWER
            app.router.routes.insert(0, app.router.routes.pop())  # before the static mount
            self.port = port
            return app

        self.fixture = fixture
        with patch("test_project_draft.app_for", side_effect=fixture):
            super().setUp()
        self.enabled = provision(self.home / "enabled", self.config, "bridge", allow_consult=True)
        self.api = Recall(self.enabled / "recall.json")

    def tearDown(self):
        self.inference.assert_not_called()

    def test_depth_and_legacy_request(self):
        self.assertNotIn("depth", ask_api.ConsultQuestion(**QUERY).model_dump())
        self.assertEqual(ask_api.ConsultQuestion(**QUERY, depth="auto").model_dump()["depth"], "auto")
        with patch.object(self.client, "request", return_value=ANSWER) as send:
            self.client.ask(**QUERY)
            send.assert_called_once_with("ask", QUERY)
            for depth in ask.DEPTHS:
                self.client.ask(**QUERY, depth=depth)
                send.assert_called_with("ask", dict(QUERY, depth=depth))
        # Older local retrieval has no depth field. A local call must stay local.
        for depth in ask.DEPTHS:
            self.assertFalse(self.api.ask(**QUERY, depth=depth)["sources"])
        self.assertFalse(self.calls)
        with patch("agent_ask.Request", ask_api.LocalQuestion), patch("agent_ask.collect", return_value=ANSWER) as collect:
            for depth in ask.DEPTHS:
                self.assertEqual(self.api.ask(**QUERY, depth=depth), ANSWER)
                self.assertEqual(collect.call_args.args[2].depth, depth)
        self.assertFalse(self.calls)

    def test_opt_in_and_scoping(self):
        self.assertIn("consult", json.loads((self.enabled / "bridge.json").read_text())["events"])
        with self.assertRaisesRegex(ask.AskError, "consult_disabled"):
            self.client.consult(**APPROVED)
        for fields in INVALID:
            with self.assertRaisesRegex(ask.AskError, "invalid_consult"):
                self.api.consult(**dict(APPROVED, **fields))
        for fields in (dict(depth=None), dict(consent=True), dict(query="仅本地"), dict(model="hidden")):
            with self.assertRaises(ValidationError):
                ask_api.ConsultQuestion(**dict(QUERY, **fields))
        self.api.token = self.store.issue("member", "lab", "Shared", "read", False)
        with self.assertRaisesRegex(ask.AskError, "unauthorized"):
            self.api.consult(**APPROVED)
        self.assertFalse(self.calls)
        self.api.token = self.reader
        self.assertEqual(self.api.consult(**QUERY, consent=True), ANSWER)
        self.assertEqual(self.calls, [("Reader", QUERY)])
        self.permitted = False
        with self.assertRaisesRegex(ask.AskError, "^unauthorized$"):
            self.api.consult(**APPROVED)
        self.assertEqual(len(self.calls), 2)

    def test_jsonl_and_provider(self):
        event = dict(APPROVED, event="consult", role="user")
        self.assertEqual(handle(self.client, event), {"error": "consult_disabled"})
        for fields in (dict(consent=1), dict(is_bot=True), dict(agent_id="other"), dict(role="assistant")):
            self.assertEqual(handle(self.api, dict(event, **fields)), {"status": "ignored"})
        cfg = json.loads((self.enabled / "bridge.json").read_text())
        output = subprocess.run(
            [sys.executable, "-B", *cfg["args"]], input=json.dumps(event)+"\n", cwd=ROOT,
            text=True, capture_output=True, timeout=10, check=True,
        )
        self.assertEqual(json.loads(output.stdout), ANSWER)
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        provider = RecallProvider()
        home = provision(self.home / "native", self.config, "hermes", author_id="member")
        provider.initialize("s", hermes_home=home, platform="chat")
        self.assertNotIn(ask.CONSULT, {s["function"]["name"] for s in provider.get_tool_schemas()})
        provider.api.allow_consult = True
        for fields in (dict(author_id="other"), dict(author_id="member", author_is_bot=True)):
            provider.on_turn_start(1, "", **fields)
            self.assertIn("error", json.loads(provider.handle_tool_call(ask.CONSULT, APPROVED)))
        provider.on_turn_start(2, "", author_id="member")
        self.assertIn("error", json.loads(provider.handle_tool_call(ask.CONSULT, QUERY)))
        self.assertEqual(json.loads(provider.handle_tool_call(ask.CONSULT, APPROVED)), ANSWER)
        self.assertEqual(self.calls, [("Bridge", dict(QUERY, depth="deep"))]*2)

    def test_network_rest_and_mcp(self):
        network = Network("127.0.0.1", 19745, (IPv4Network("127.0.0.0/8"),))
        gateway = NetworkAPI(self.fixture(self.store, self.port), self.store, self.port, network)
        key = self.store.issue("member", "lab", "Remote", "read", True, network=True)

        async def remote(scope, receive, send):
            if scope["type"] == "http":
                scope.update(server=(network.address, network.port), client=("127.0.0.1", 4321))
            await gateway(scope, receive, send)

        with TestClient(remote, base_url=network.url) as client:
            headers = {"X-API-Key": key, "Accept": "application/json, text/event-stream"}
            self.assertIn("/v1/consult", client.get("/openapi.json", headers=headers).json()["paths"])
            denied = client.post("/v1/consult", json=QUERY, headers={"X-API-Key": self.reader})
            self.assertEqual(denied.status_code, 401)
            self.assertEqual(client.post("/v1/consult", json=APPROVED, headers=headers).status_code, 422)
            self.assertEqual(client.post("/v1/consult", json=QUERY, headers=headers).json(), ANSWER)
            rpc = dict(jsonrpc="2.0", id=1, method="tools/call",
                       params=dict(name=ask.CONSULT, arguments=APPROVED))
            self.assertTrue(client.post("/mcp", headers=headers, json=rpc).json()["result"]["isError"])
            headers["X-Recall-Consult"] = "1"
            result = client.post("/mcp", headers=headers, json=rpc).json()["result"]
            self.assertEqual(result["structuredContent"], ANSWER)
            with self.store.db(True) as db:
                db.execute("DELETE FROM network_grants WHERE client_id=?", (self.store.auth(key)["id"],))
            self.assertEqual(client.post("/mcp", headers=headers, json=rpc).status_code, 401)
        self.assertEqual([name for name, _ in self.calls], ["Remote", "Remote"])

    def test_mcp(self):
        asyncio.run(self.mcp())

    async def mcp(self):
        for path, count in ((self.config, 7), (self.api.path, 8)):
            info = await doctor(path)
            for key in ("stdio", "streamable-http"):
                self.assertEqual(len(info[key]["tools"]), count)
        cmd = StdioServerParameters(command=sys.executable, args=[
            "-B", str(ROOT / "adapters/mcp_stdio.py"), "--config", str(self.api.path)])
        async with stdio_client(cmd) as (r, w), ClientSession(r, w) as session:
            await self.exercise(session)
        shared = self.store.issue("member", "lab", "Team", "read", False)
        for key, opt in ((self.reader, True), (self.reader, False), (shared, True)):
            headers = {"Authorization": "Bearer " + key}
            if opt:
                headers["X-Recall-Consult"] = "1"
            async with httpx.AsyncClient(headers=headers, trust_env=False) as client:
                async with streamable_http_client(self.url + "/mcp", http_client=client) as (r, w, _):
                    async with ClientSession(r, w) as session:
                        if opt and key != shared:
                            await self.exercise(session)
                        else:
                            await session.initialize()
                            self.assertNotIn(ask.CONSULT, {t.name for t in (await session.list_tools()).tools})
                            self.assertTrue((await session.call_tool(ask.CONSULT, APPROVED)).isError)
        self.assertEqual([name for name, _ in self.calls], ["Bridge", "Bridge", "Reader", "Reader"])

    async def exercise(self, session):
        await session.initialize()
        tools = {t.name: t for t in (await session.list_tools()).tools}
        self.assertTrue(tools[ask.CONSULT].annotations.openWorldHint)
        self.assertFalse(tools[ask.CONSULT].annotations.idempotentHint)
        self.assertEqual(tools[ask.CONSULT].inputSchema, ask.consult_schema())
        before = len(self.calls)
        for fields in INVALID:
            failed = await session.call_tool(ask.CONSULT, dict(APPROVED, **fields))
            self.assertTrue(failed.isError)
            self.assertNotIn("hidden", str(failed))
        self.assertTrue((await session.call_tool(ask.CONSULT, QUERY)).isError)
        self.assertFalse((await session.call_tool(ask.NAME, dict(QUERY, depth="explore"))).isError)
        self.assertEqual(before, len(self.calls))
        result = await session.call_tool(ask.CONSULT, APPROVED)
        self.assertEqual(result.structuredContent, ANSWER, result)
        self.assertEqual(self.calls[-1][1], dict(QUERY, depth="deep"))
        self.permitted = False
        denied = await session.call_tool(ask.CONSULT, APPROVED)
        self.permitted = True
        self.assertTrue(denied.isError)
        self.assertIn("unauthorized", str(denied))
        self.assertNotIn("hidden", str(denied))

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_node(self):
        subprocess.run(["node", "tests/node_consult.mjs", str(self.config), str(self.api.path)],
                       cwd=ROOT, input=json.dumps(APPROVED), text=True, check=True, timeout=12)
        self.assertEqual(self.calls, [("Bridge", dict(QUERY, depth="deep"))])

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed host smoke")
    def test_installed(self):
        self.config = self.api.path
        self.run_hosts(lambda host: APPROVED)
        self.assertEqual(self.calls, [("Bridge", dict(QUERY, depth="deep"))]*2)
