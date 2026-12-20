"""Isolated tool tests. No installed host, model or retrieval branch required."""

import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from adapters.recall.client import handoff_schema
from memory import Store
from recall import app_for
from test_bridge_handoff import FOCUSED, FOUND, ROOT, TOKEN, Service
from test_store import Stub

TOOL = "recall_handoff"
INVALID = [{}] + [dict(FOCUSED, **fields) for fields in (
    {"topic": " "}, {"topic": ["hidden"]}, {"owner": "hidden"},
    {"branch": "/Users/hidden/data"}, {"focus": "token=hidden"},
    {"focus": "ｔｏｋｅｎ＝hidden"}, {"focus": "user: hidden"}, {"limit": "6"}, {"limit": True},
    {"budget": 6001}, {"limit": 0}, {"budget": 512.0}, {"ctx": "hidden"},
)]


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        self.server = server
        server.calls = []
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.config = self.home / "recall.json"
        self.config.write_text(json.dumps(dict(
            url=f"http://127.0.0.1:{server.server_port}", token=TOKEN, author_id="member",
        )))
        self.config.chmod(0o600)

    async def test_stdio(self):
        cmd = StdioServerParameters(
            command=sys.executable,
            args=["-B", str(ROOT / "adapters/mcp_stdio.py"), "--config", str(self.config)],
        )
        async with stdio_client(cmd) as (read, write), ClientSession(read, write) as client:
            await client.initialize()
            tools = {t.name: t for t in (await client.list_tools()).tools}
            self.assertNotIn("recall_propose", tools)
            self.assertTrue(tools[TOOL].annotations.readOnlyHint)
            self.assertEqual(tools[TOOL].inputSchema, handoff_schema())
            for args in INVALID:
                result = await client.call_tool(TOOL, args)
                self.assertTrue(result.isError)
                self.assertNotIn("hidden", result.content[0].text)
            self.server.private = False
            result = await client.call_tool(TOOL, FOCUSED)
            self.assertTrue(result.isError)
            self.assertIn("unauthorized", result.content[0].text)
            self.assertFalse(self.server.calls)
            self.server.private = True
            result = await client.call_tool(TOOL, FOCUSED)
            self.assertEqual(result.structuredContent, FOUND)
            self.assertEqual(json.loads(result.content[0].text), FOUND)
            self.assertEqual(self.server.calls, [("/v1/handoff", FOCUSED)])
            result = await client.call_tool(TOOL, {"topic": "404"})
            self.assertTrue(result.isError)
            self.assertIn("handoff_unavailable", result.content[0].text)
            self.assertNotIn("private error", result.content[0].text)

    def test_provider(self):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        provider = RecallProvider()
        provider.initialize("s", hermes_home=self.home, platform="chat")
        schemas = {s["function"]["name"]: s["function"] for s in provider.get_tool_schemas()}
        self.assertEqual(schemas[TOOL]["parameters"], handoff_schema())

        def call(args=FOCUSED, **kw):
            return json.loads(provider.handle_tool_call(TOOL, args, **kw))

        for kw in (
            {}, {"author_id": "other"}, {"author_id": "member", "author_is_bot": True},
            {"author_id": "member", "is_bot": True}, {"author_id": "member", "agent_id": "bot"},
        ):
            provider.on_turn_start(1, "local", **kw)
            self.assertIn("error", call())
        provider.on_turn_start(2, "local", author_id="member")
        for kw in (dict(session_id="wrong"), dict(turn_author={"id": "other"}),
                   dict(author_is_bot=True), dict(agent_id="agent"), dict(author_id="other")):
            self.assertIn("error", call(**kw))
        for args in INVALID:
            self.assertEqual(call(args), {"error": "invalid_handoff"})
        self.assertFalse(self.server.calls)
        self.assertEqual(call(session_id="s"), FOUND)
        self.assertEqual(call({"topic": "404"}), {"error": "handoff_unavailable"})
        provider.on_session_switch("next")
        self.assertIn("error", call())
        provider.initialize("s", hermes_home=self.home, platform="chat", agent_context="child")
        provider.on_turn_start(3, "local", author_id="member")
        self.assertIn("error", call())
        self.assertEqual(len(self.server.calls), 2)


class StreamableTests(unittest.TestCase):
    def test_scope_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            store = Store(Path(tmp), Stub())
            reader = store.issue("a", "one", "viewer", "read", True)
            writer = store.issue("b", "two", "writer", "write", True)
            limited = store.issue("b", "two", "limited", "read", False)
            with TestClient(app_for(store, port), base_url=f"http://127.0.0.1:{port}") as client:
                def call(key, args):
                    response = client.post("/mcp", headers={
                        "Authorization": "Bearer " + key,
                        "Accept": "application/json, text/event-stream",
                    }, json=dict(jsonrpc="2.0", id=1, method="tools/call",
                                 params=dict(name=TOOL, arguments=args)))
                    self.assertEqual(response.status_code, 200)
                    return response.json()["result"]

                with patch.dict(sys.modules, {"handoff": None}):
                    self.assertIn("handoff_unavailable", str(call(reader, FOCUSED)))
                collect = Mock(return_value=FOUND)
                module = SimpleNamespace(Request=SimpleNamespace, collect=collect)
                with patch.dict(sys.modules, {"handoff": module}):
                    self.assertIn("unauthorized", str(call(limited, FOCUSED)))
                    for args in INVALID:
                        result = call(reader, args)
                        self.assertTrue(result["isError"])
                        self.assertNotIn("hidden", str(result))
                    collect.assert_not_called()
                    for key in (reader, writer):
                        self.assertEqual(call(key, FOCUSED)["structuredContent"], FOUND)
                        collect.assert_called_with(store, store.auth(key), SimpleNamespace(**FOCUSED))
                    collect.side_effect = ValueError("hidden")
                    result = call(reader, FOCUSED)
                    self.assertTrue(result["isError"])
                    self.assertNotIn("hidden", str(result))
