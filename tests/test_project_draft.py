"""Synthetic loopback lab. Set RECALL_TEST_PROJECT_HOSTS=1 to include installed apps."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

import agent_tools
from adapters import Recall
from adapters.bridge import handle
from adapters.recall import project
from assist import Assistant
from connect import provision
from memory import Store
from recall import app_for
from test_agent import until
from test_store import Stub

ROOT = Path(__file__).resolve().parents[1]
DRAFT = dict(topic="桦木", title="回归检查", body="独立环境验收完成", stage="tested",
             evidence="隔离检查第七次通过", branch="feature/test", event_id="event-17", consent=True)
INVALID = [
    dict(consent=False), dict(consent=1), dict(consent="true"), dict(event_id=" "),
    dict(event_id="x" * 257), dict(topic=""), dict(branch="/Users/hidden/file"),
    dict(stage="confirmed"), dict(stage="released", evidence=""), dict(evidence="token=hidden"),
    dict(owner="hidden"), dict(project="hidden"), dict(scope="shared"), dict(status="active"),
    dict(certainty="confirmed"), dict(record={}), dict(id="hidden"), dict(ctx="hidden"),
    dict(title="user: hidden"), dict(body="ｔｏｋｅｎ＝hidden"), dict(body="a\nb"),
]


class HostLab(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.home / "store", Stub())
        self.studio = self.store.issue("member", "lab", "Studio", "studio", True)
        self.writer = self.store.issue("member", "lab", "Bridge", "write", True)
        self.reader = self.store.issue("member", "lab", "Reader", "read", True)
        sock = self.enterContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.inference = self.enterContext(patch.object(Assistant, "complete", side_effect=AssertionError))
        with patch.object(Assistant, "config", return_value=None):
            app = app_for(self.store, port)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(setattr, server, "should_exit", True)
        until(lambda: server.started)
        self.config = self.home / "client.json"
        self.config.write_text(json.dumps(dict(url=self.url, token=self.writer)))
        self.config.chmod(0o600)
        self.client = Recall(self.config)
        self.http = self.enterContext(httpx.Client(base_url=self.url, trust_env=False))

    def run_hosts(self, arguments):
        env = dict(PATH=os.environ["PATH"], HOME=str(self.home), TMPDIR=str(self.home),
                   PYTHONDONTWRITEBYTECODE="1", LANG="en_US.UTF-8")
        for host in ("codex", "hermes"):
            home = provision(self.home / host, self.config, host)
            script = ROOT / "tests/project_host.py"
            if host == "hermes":
                env["HERMES_HOME"] = str(home)
                env["PYTHONPATH"] = os.environ["RECALL_HERMES_SOURCE"]
                cmd = [os.environ["RECALL_HERMES_PYTHON"], "-B", str(script)]
            else:
                env["CODEX_HOME"] = str(home)
                cmd = [sys.executable, "-B", str(script)]
            subprocess.run(cmd, input=json.dumps(arguments(host)), text=True,
                           cwd=self.home, env=env, check=True, timeout=45)


class ProjectDraftTests(HostLab):
    def agent(self, op, **kw):
        r = self.http.post("/v1/studio/agent", json=dict(op=op, **kw),
                           headers={"Authorization": "Bearer " + self.studio})
        r.raise_for_status()
        return r.json()

    def test_transports_agent_and_replay(self):
        self.agent("watch", enabled=True)
        first = asyncio.run(self.stdio())
        self.assertEqual(set(first), {"id", "status", "scope", "revision"})
        self.assertEqual(first, dict(id=first["id"], status="draft", scope="private", revision=1))
        self.assertEqual(first, self.client.propose_project(**DRAFT))
        event = dict(DRAFT, event="propose_project", role="user")
        self.assertEqual(first, handle(self.client, event))
        self.assertEqual(handle(self.client, dict(event, is_bot=True)), {"status": "ignored"})
        self.assertEqual(first, asyncio.run(self.stream(self.writer)))
        asyncio.run(self.stream(self.reader))
        self.assertFalse(self.client.handoff("桦木", branch="feature/test")["items"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0], 1)
            refs = [[first["id"], 1]]
            note, = agent_tools.load(db, ("lab", "member"), refs)
            self.assertEqual(note["record"], dict(topic="桦木", branch="feature/test", stage="tested",
                                                   evidence=DRAFT["evidence"], certainty="reported"))
            with self.assertRaises(agent_tools.Obsolete):
                agent_tools.load(db, ("lab", "other"), refs)
        job, = self.agent("list")["items"]
        self.assertEqual(job["mode"], "watch")
        def checked():
            result = self.agent("get", id=job["id"])
            return result if result["state"] == "ready" else None

        ready = until(checked)
        self.assertEqual(ready["notes"][0]["id"], first["id"])
        self.inference.assert_not_called()

    async def stdio(self):
        cmd = StdioServerParameters(command=sys.executable, args=[
            "-B", str(ROOT / "adapters/mcp_stdio.py"), "--config", str(self.config)])
        async with stdio_client(cmd) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tool = next(t for t in (await session.list_tools()).tools if t.name == project.NAME)
            self.assertEqual(tool.inputSchema, project.schema())
            self.assertTrue(tool.annotations.idempotentHint)
            self.assertFalse(tool.annotations.readOnlyHint)
            return await self.exercise(session)

    async def stream(self, token):
        async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token}, trust_env=False) as http:
            async with streamable_http_client(self.url + "/mcp", http_client=http) as (r, w, _):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    if token == self.reader:
                        self.assertNotIn(project.NAME, {t.name for t in (await session.list_tools()).tools})
                        self.assertTrue((await session.call_tool(project.NAME, DRAFT)).isError)
                        return
                    return await self.exercise(session)

    async def exercise(self, session):
        for fields in INVALID:
            bad = await session.call_tool(project.NAME, dict(DRAFT, **fields))
            self.assertTrue(bad.isError)
            self.assertNotIn("hidden", str(bad))
        result = await session.call_tool(project.NAME, DRAFT)
        self.assertFalse(result.isError, result)
        for field in ("branch", "body", "evidence"):
            bad = await session.call_tool(project.NAME, dict(DRAFT, **{field: "hidden"}))
            self.assertTrue(bad.isError)
            self.assertNotIn("hidden", str(bad))
        return result.structuredContent

    def test_no_fallback_or_automatic_retry(self):
        rights = self.client.capabilities()
        for grants, code in (
            (dict(rights, private=False), "unauthorized"),
            (dict(rights, tools=[]), "project_draft_unavailable"),
        ):
            request = Mock(return_value=grants)
            with self.assertRaisesRegex(project.DraftError, code):
                project.submit(request, DRAFT)
            request.assert_called_once_with("capabilities")
        request = Mock(side_effect=[rights, TimeoutError("hidden")])
        with self.assertRaisesRegex(project.DraftError, "^request_failed$"):
            project.submit(request, DRAFT)
        self.assertEqual(request.call_count, 2)
        self.assertNotIn(DRAFT["event_id"], str(request.call_args))

    def test_reviewed_event_does_not_reopen(self):
        saved = self.client.propose_project(**DRAFT)
        actor = self.store.auth(self.studio)
        data = project.payload(**DRAFT)
        data.update(id=saved["id"], revision=1, status="active")
        self.store.save(actor, data)
        with self.assertRaisesRegex(project.DraftError, "draft_no_longer_pending"):
            self.client.propose_project(**DRAFT)
        current = self.store.read(actor, saved["id"])
        self.assertEqual((current["status"], current["revision"]), ("active", 2))

    def test_native_and_no_watch(self):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        p = RecallProvider()
        home = provision(self.home / "profile", self.config, "hermes", author_id="author")
        p.initialize("s", hermes_home=home, platform="chat")
        self.assertIn(project.NAME, {s["function"]["name"] for s in p.get_tool_schemas()})

        def call(args=DRAFT, **kw):
            return json.loads(p.handle_tool_call(project.NAME, args, **kw))

        for turn in ({}, dict(author_id="other"), dict(author_id="author", author_is_bot=True)):
            p.on_turn_start(1, "", **turn)
            self.assertIn("error", call())
        p.on_turn_start(2, "", author_id="author")
        for kw in (dict(session_id="other"), dict(turn_author={"id": "other"}), dict(is_bot=True)):
            self.assertIn("error", call(**kw))
        for fields in INVALID:
            self.assertEqual(call(dict(DRAFT, **fields)), {"error": "invalid_project_draft"})
        with self.store.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM notes").fetchone())
        receipt = call(session_id="s")
        self.assertEqual(receipt["status"], "draft")
        self.assertEqual(call(), receipt)
        p.api.token = self.reader
        self.assertNotIn(project.NAME, {s["function"]["name"] for s in p.get_tool_schemas()})
        self.assertEqual(call(), {"error": "unauthorized"})
        self.assertFalse(self.agent("list")["items"])
        self.inference.assert_not_called()

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed host smoke")
    def test_installed_hosts(self):
        self.run_hosts(lambda host: dict(DRAFT, event_id=host))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM project_records").fetchone()[0], 2)
        self.inference.assert_not_called()
