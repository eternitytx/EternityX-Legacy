"""Local Q&A transport contract with a synthetic store and optional retrieval module."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from adapters import ask_api
from adapters.bridge import handle
from adapters.recall import ask
from test_project_draft import HostLab, ROOT

QUERY = dict(query="桦木测试了吗", topic="桦木", branch="feature/check", limit=1)
INVALID = [
    dict(limit=True), dict(limit="1"), dict(limit=0), dict(limit=9), dict(limit=1.0),
    dict(topic=""), dict(topic=" "), dict(branch="/Users/hidden"), dict(query="a"),
    dict(query="甲"*401), dict(query="token=hidden"), dict(query="ｔｏｋｅｎ＝hidden"),
    dict(mode="cloud"), dict(model="hidden"), dict(owner="hidden"), dict(ctx="hidden"),
    dict(project="hidden"), dict(scope="private"), dict(consent=True), dict(query=["hidden"]),
]


class AskTests(HostLab):
    def setUp(self):
        super().setUp()
        self.headers = {"Authorization": "Bearer " + self.reader}
        self.config.write_text(json.dumps(dict(url=self.url, token=self.reader)))
        self.client.token = self.reader
        self.member = self.store.auth(self.reader)
        for branch, evidence in (("feature/check", "周三测试通过"), ("main", "周五测试通过")):
            saved = self.store.save(self.store.auth(self.writer), dict(
                title="桦木测试", body="测试完成", scope="private", kind="event",
                record=dict(topic="桦木", branch=branch, stage="tested", evidence=evidence),
            ))
            if branch == QUERY["branch"]:
                self.uid = saved["id"]
        try:
            import agent_ask
        except ModuleNotFoundError as exc:
            if exc.name != "agent_ask":
                raise
            # Only replace the retrieval seam when this branch runs by itself.
            agent_ask = SimpleNamespace(Request=ask_api.LocalQuestion, collect=self.fixture)
            self.enterContext(patch.dict(sys.modules, {"agent_ask": agent_ask}))
        self.collect = self.enterContext(patch.object(agent_ask, "collect", wraps=agent_ask.collect))

    def fixture(self, store, actor, request):
        self.assertIs(store, self.store)
        self.assertEqual(actor["user"], "member")
        self.assertEqual(actor["project"], "lab")
        sources = []
        if request.model_dump() == QUERY:
            sources.append(dict(id=self.uid, revision=1, title="桦木测试", excerpt="周三测试通过",
                                client="Bridge", scope="private", kind="event", topic=request.topic,
                                branch=request.branch, stage="tested"))
        return dict(answer="周三测试通过" if sources else "无结果", sources=sources,
                    steps=["核对来源"], needs_review=True)

    def verify(self, result):
        self.assertEqual(set(result), {"answer", "sources", "steps", "needs_review"})
        self.assertIn("周三", result["answer"])
        self.assertNotIn("周五", str(result))
        self.assertEqual([s["id"] for s in result["sources"]], [self.uid])
        self.assertEqual(result["sources"][0]["branch"], QUERY["branch"])
        self.assertTrue(result["needs_review"])

    def test_rest_and_events(self):
        manifest = self.http.get("/v1/manifest").json()
        self.assertEqual(manifest["operations"]["ask"], "POST /v1/ask")
        self.assertIn(ask.NAME, self.client.capabilities()["tools"])
        self.assertEqual(self.http.post("/v1/ask", json=QUERY).status_code, 401)
        for fields in INVALID:
            r = self.http.post("/v1/ask", json=dict(QUERY, **fields), headers=self.headers)
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("hidden", r.text)
        self.collect.assert_not_called()
        self.verify(self.client.ask(**QUERY))
        self.assertEqual(self.collect.call_args.args[1], self.member)
        self.assertEqual(self.client.ask("桦木测试了吗", topic="桦木")["sources"], [])
        self.assertEqual(self.collect.call_args.args[2].limit, 6)
        event = dict(QUERY, event="ask", role="user", consent=True)
        self.verify(handle(self.client, event))
        for fields in (dict(consent=1), dict(role="assistant"), dict(is_bot=True)):
            self.assertEqual(handle(self.client, dict(event, **fields)), {"status": "ignored"})
        self.assertEqual(handle(self.client, dict(event, mode="cloud")), {"error": "invalid_ask"})
        self.inference.assert_not_called()
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM agent_jobs").fetchone())
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 2)

    def test_permissions_and_errors(self):
        shared = self.store.issue("member", "lab", "Team", "read", False)
        self.client.token = shared
        with self.assertRaisesRegex(ask.AskError, "unauthorized"):
            self.client.ask(**QUERY)
        self.collect.assert_not_called()
        self.assertEqual(self.client.ask("不存在的标记")["sources"], [])
        self.assertFalse(self.collect.call_args.args[1]["private"])
        self.collect.side_effect = ValueError("hidden")
        with self.assertRaisesRegex(ask.AskError, "^invalid_ask$"):
            self.client.ask("普通提问")
        with patch.dict(sys.modules, {"agent_ask": None}):
            with self.assertRaisesRegex(ask.AskError, "ask_unavailable"):
                self.client.ask("普通提问")
        self.inference.assert_not_called()

    def test_fail_closed_on_malformed_sources(self):
        result = self.client.ask(**QUERY)
        for fields in (dict(branch="main"), dict(topic="其他"), dict(scope="auto"), dict(revision=True)):
            altered = dict(result["sources"][0], **fields)
            self.collect.return_value = dict(result, sources=[altered])
            with self.assertRaisesRegex(ask.AskError, "^request_failed$"):
                self.client.ask(**QUERY)
        self.collect.return_value = result
        self.client.token = self.store.issue("member", "lab", "Shared", "read", False)
        with self.assertRaisesRegex(ask.AskError, "^request_failed$"):
            self.client.ask("普通问题")

    def test_mcp(self):
        asyncio.run(self.transports())
        self.inference.assert_not_called()

    async def transports(self):
        cmd = StdioServerParameters(command=sys.executable, args=[
            "-B", str(ROOT / "adapters/mcp_stdio.py"), "--config", str(self.config)])
        async with stdio_client(cmd) as (r, w), ClientSession(r, w) as session:
            await self.exercise(session)
        async with httpx.AsyncClient(headers=self.headers, trust_env=False) as http:
            async with streamable_http_client(self.url + "/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await self.exercise(session)

    async def exercise(self, session):
        await session.initialize()
        tools = {t.name: t for t in (await session.list_tools()).tools}
        self.assertTrue(tools[ask.NAME].annotations.readOnlyHint)
        self.assertEqual(tools[ask.NAME].inputSchema, ask.schema())
        self.assertNotIn("recall_propose_project", tools)
        before = self.collect.call_count
        for fields in INVALID:
            bad = await session.call_tool(ask.NAME, dict(QUERY, **fields))
            self.assertTrue(bad.isError)
            self.assertNotIn("hidden", str(bad))
        self.assertEqual(before, self.collect.call_count)
        result = await session.call_tool(ask.NAME, QUERY)
        self.assertFalse(result.isError, result)
        self.verify(result.structuredContent)
        self.assertEqual(json.loads(result.content[0].text), result.structuredContent)

    def test_provider(self):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        provider = RecallProvider()
        self.config.rename(self.home / "recall.json")
        provider.initialize("s", hermes_home=self.home, platform="cli")
        provider.on_turn_start(1, "synthetic", author_is_bot=True)
        self.assertIn("error", json.loads(provider.handle_tool_call(ask.NAME, QUERY)))
        provider.on_turn_start(2, "synthetic")
        for kw in (dict(session_id="other"), dict(author_id="other"), dict(agent_id="child")):
            self.assertIn("error", json.loads(provider.handle_tool_call(ask.NAME, QUERY, **kw)))
        self.collect.assert_not_called()
        self.verify(json.loads(provider.handle_tool_call(ask.NAME, QUERY)))

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_node(self):
        subprocess.run(["node", "tests/node_ask.mjs", str(self.config)], cwd=ROOT,
                       input=json.dumps(QUERY), text=True, check=True, timeout=15)

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed host smoke")
    def test_installed_hosts(self):
        self.run_hosts(lambda host: QUERY)
        self.assertEqual(self.collect.call_count, 2)
        self.inference.assert_not_called()
