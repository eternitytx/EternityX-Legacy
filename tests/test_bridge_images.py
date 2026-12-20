"""Synthetic image protocol with real credentials, loopback transports and optional hosts."""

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
from fastapi import HTTPException, Request
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from adapters.bridge import handle
from adapters.recall import images
from connect import provision
from recall import app_for
from test_project_draft import HostLab, ROOT

ARGS = dict(query="蓝色风车", limit=1, target="images")
ROW = dict(id="a"*32, title="风车", caption="蓝色风车", ocr="春天", labels=["蓝色"],
           width=640, height=480, matched=["caption"], score=0.7, target="images")
BAD = [dict(limit=v) for v in (True, 0, 21, "2", 1.0)] + [
    dict(query=" "), dict(query="token=hidden"), dict(query="https://hidden"),
    dict(query=["hidden"]), dict(project="hidden"), dict(id="hidden"), dict(ctx="hidden"),
]


class ImageTests(HostLab):
    def setUp(self):
        self.calls = []
        with patch("test_project_draft.app_for", side_effect=self.fixture):
            super().setUp()

    def fixture(self, store, port):
        app = app_for(store, port)

        @app.post("/v1/images/search")
        def endpoint(request: Request, body: dict):
            actor = store.auth(request.headers["authorization"].removeprefix("Bearer "))
            self.assertEqual(set(body), {"query", "limit"})
            return self.collect(store, actor, **body)

        app.router.routes.insert(0, app.router.routes.pop())
        return app

    def collect(self, store, actor, query, limit):
        self.calls.append((query, limit))
        self.assertIs(store, self.store)
        self.assertTrue(actor["private"])
        self.assertIn(actor["access"], ("read", "write"))
        self.assertEqual((actor["user"], actor["project"]), ("member", "lab"))
        if query == "旧版":
            raise HTTPException(404, "hidden")
        if query == "撤权":
            raise HTTPException(403, "hidden")
        if query == "无结果":
            return {"items": []}
        if query == "多余":
            return {"items": [dict(ROW, thumbnail="hidden")]}
        if query == "长文":
            return {"items": [dict(ROW, ocr="春"*600)]}
        return {"items": [ROW]}

    def test_clients(self):
        self.client.search("默认")
        self.assertFalse(self.calls)
        self.assertEqual(self.client.search(**ARGS), [ROW])
        self.assertEqual(handle(self.client, dict(event="search", **ARGS)), {"items": [ROW]})
        self.assertEqual(self.client.search("无结果", target="images"), [])
        self.assertEqual(len(self.client.search("长文", target="images")[0]["ocr"]), 500)
        for q, code in [("旧版", "image_search_unavailable"), ("撤权", "unauthorized"),
                        ("多余", "invalid_image_response")]:
            with self.assertRaisesRegex(images.ImageSearchError, "^" + code + "$"):
                self.client.search(q, target="images")
        self.calls.clear()
        with self.assertRaises(ValueError):
            self.client.read(ROW["id"], target="images")
        for bad in BAD + [dict(is_bot=True), dict(role="assistant"), dict(consent=False)]:
            self.assertNotIn("items", handle(self.client, dict(ARGS, event="search", **bad)))
        for key in (self.studio, self.store.issue("member", "lab", "public", "read", False)):
            self.client.token = key
            with self.assertRaisesRegex(images.ImageSearchError, "unauthorized"):
                self.client.search(**ARGS)
        self.assertFalse(self.calls)
        self.inference.assert_not_called()

    def test_response(self):
        for change in [dict(id="X"*32), dict(width=True), dict(height=-1), dict(score=float("nan")),
                       dict(labels=[1]), dict(matched="text"), dict(ocr=None), dict(title="https://hidden"),
                       dict(caption="data:image/png;base64,hidden"), dict(target="library"), dict(url="")]:
            with self.assertRaises(images.ImageSearchError):
                images.checked({"items": [dict(ROW, **change)]}, 1)
        for result in [None, [], {"items": [ROW, ROW]}, {"items": [], "preview": {}}]:
            with self.assertRaises(images.ImageSearchError):
                images.checked(result, 1)

    def test_mcp(self):
        with patch.dict(sys.modules, {"image_library": SimpleNamespace(client_search=self.collect)}):
            asyncio.run(self.transports())
        self.inference.assert_not_called()

    async def transports(self):
        cmd = StdioServerParameters(command=sys.executable, args=[
            "-B", str(ROOT / "adapters/mcp_stdio.py"), "--config", str(self.config)])
        async with stdio_client(cmd) as (r, w), ClientSession(r, w) as session:
            await self.exercise(session, 7)
        public = self.store.issue("member", "lab", "public", "read", False)
        for key in (self.reader, public):
            headers = {"Authorization": "Bearer " + key}
            async with httpx.AsyncClient(headers=headers, trust_env=False) as http:
                async with streamable_http_client(self.url + "/mcp", http_client=http) as (r, w, _):
                    async with ClientSession(r, w) as session:
                        await self.exercise(session, 5, key != public)

    async def exercise(self, session, count, allowed=True):
        await session.initialize()
        tools = {t.name: t for t in (await session.list_tools()).tools}
        self.assertEqual(len(tools), count)
        for name in ("recall_search", "recall_read"):
            targets = tools[name].inputSchema["properties"]["target"]["enum"]
            self.assertEqual("images" in targets, name == "recall_search")
        self.calls.clear()
        read = await session.call_tool("recall_read", dict(target="images", memory_id=ROW["id"]))
        self.assertTrue(read.isError)
        for change in BAD:
            result = await session.call_tool("recall_search", dict(ARGS, **change))
            self.assertTrue(result.isError)
            self.assertNotIn("hidden", str(result))
        self.assertFalse(self.calls)
        result = await session.call_tool("recall_search", ARGS)
        if allowed:
            self.assertFalse(result.isError, result)
            self.assertEqual(json.loads(result.content[0].text), {"items": [ROW]})
            self.assertEqual(self.calls, [("蓝色风车", 1)])
        else:
            self.assertTrue(result.isError)
            self.assertFalse(self.calls)

    def test_provider(self):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        provider = RecallProvider()
        self.config.rename(self.home / "recall.json")
        provider.initialize("s", hermes_home=self.home, platform="cli")
        provider.on_turn_start(1, "风车", author_is_bot=True)
        self.assertIn("error", json.loads(provider.handle_tool_call("recall_search", ARGS)))
        provider.on_turn_start(2, "风车")
        for kw in (dict(session_id="other"), dict(author_id="other"), dict(agent_id="child")):
            self.assertIn("error", json.loads(provider.handle_tool_call("recall_search", ARGS, **kw)))
        self.assertFalse(self.calls)
        self.assertEqual(json.loads(provider.handle_tool_call("recall_search", ARGS)), {"items": [ROW]})

    @unittest.skipUnless(shutil.which("node"), "requires Node")
    def test_node(self):
        subprocess.run(["node", "tests/node_images.mjs", str(self.config)], cwd=ROOT,
                       check=True, timeout=15)

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed hosts")
    def test_hosts(self):
        for host in ("codex", "hermes"):
            home = provision(self.home / host, self.config, host)
            env = dict(PATH=os.environ["PATH"], HOME=str(self.home), TMPDIR=str(self.home),
                       PYTHONDONTWRITEBYTECODE="1", LANG="en_US.UTF-8")
            env[host.upper() + "_HOME"] = str(home)
            python = sys.executable
            if host == "hermes":
                env["PYTHONPATH"] = os.environ["RECALL_HERMES_SOURCE"]
                python = os.environ["RECALL_HERMES_PYTHON"]
            code = f"""
import sys, json
sys.path.insert(0, {str(ROOT / 'tests')!r})
import project_host as h
h.TOOL = "recall_search"
assert h.{host}(json.load(sys.stdin)) == {{"items": [{ROW!r}]}}
"""
            subprocess.run([python, "-B", "-c", code], input=json.dumps(ARGS), text=True,
                           cwd=self.home, env=env, check=True, timeout=45)
        self.assertEqual(self.calls, [("蓝色风车", 1)] * 2)
        self.inference.assert_not_called()
