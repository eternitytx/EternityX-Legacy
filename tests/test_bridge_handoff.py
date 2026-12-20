"""End-to-end SDK and subprocess checks with a synthetic loopback server."""

import json
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from adapters import HandoffError, Recall
from connect import provision

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "a" * 48
DEFAULT = dict(topic="青枫", branch="", limit=6, budget=1800)
FOCUSED = dict(topic="青枫", branch="feature/check", limit=1, budget=512, focus="验收")
EMPTY = dict(version=1, release="unknown", items=[], text="没有记录", omitted=0)
FOUND = dict(EMPTY, items=[dict(stage="tested", certainty="confirmed")], text="仅测试", extra=1)
ERRORS = {"401": "unauthorized", "403": "unauthorized", "404": "handoff_unavailable",
          "405": "handoff_unavailable", "500": "request_failed", "bad": "request_failed",
          "truncated": "request_failed"}


class Service(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        routes = {"/v1/manifest": dict(name="Recall", api_version=1),
                  "/v1/capabilities": dict(access="read", private=getattr(self.server, "private", True))}
        if self.path not in routes or self.headers.get("Authorization") != "Bearer " + TOKEN:
            return self.reply(403, {})
        self.reply(200, routes[self.path])

    def do_POST(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, data))
        if self.headers.get("Authorization") != "Bearer " + TOKEN:
            return self.reply(401, {})
        if self.path == "/v1/context":
            return self.reply(200, {"text": "仅测试", "items": [{}]})
        if self.path == "/v1/memories":
            return self.reply(200, {"status": "active"})
        topic = data["topic"]
        if topic == "truncated":
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(json.dumps(EMPTY).encode())
            self.close_connection = True
            return
        if topic == "bad":
            return self.reply(200, {"items": []})
        if topic in ERRORS:
            return self.reply(int(topic), {"detail": "private error"})
        self.reply(200, FOUND if data == FOCUSED else EMPTY)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        server.calls = self.calls = []
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.config = Path(tmp.name) / "recall.json"
        self.config.write_text(json.dumps(dict(
            url=f"http://127.0.0.1:{server.server_port}", token=TOKEN,
            author_id="member", capture="off",
        )))
        self.config.chmod(0o600)
        self.api = Recall(self.config)

    def test_python(self):
        self.assertEqual(self.api.handoff("青枫"), EMPTY)
        self.assertEqual(self.api.handoff(**FOCUSED), FOUND)
        self.assertEqual(self.calls, [("/v1/handoff", DEFAULT), ("/v1/handoff", FOCUSED)])
        for topic, code in ERRORS.items():
            with self.assertRaises(HandoffError) as raised:
                self.api.handoff(topic)
            self.assertEqual(raised.exception.code, code)
        self.assertEqual(len(self.calls), 2 + len(ERRORS))
        self.assertFalse(self.api.cache.exists())

    def test_bounds(self):
        for fields in (
            dict(topic=" "), dict(topic="x"*81), dict(branch="x"*121),
            dict(limit=True), dict(limit=0), dict(limit=13), dict(budget=511),
            dict(budget=6001), dict(budget=600.0), dict(focus="x"*201),
            dict(focus="密码：synthetic"), dict(focus="user: private"),
            dict(focus="a\nb"), dict(focus="/Users/name/path"), dict(branch="x.recallkey"),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.api.handoff(**dict(DEFAULT, **fields))
        self.assertEqual(self.calls, [])
        self.api.handoff("枫"*80, branch="树"*120, limit=12, budget=6000, focus="🌱"*200)
        self.assertEqual(len(self.calls), 1)

    def test_jsonl_private_turns(self):
        profile = provision(self.config.parent / "bridge", self.config, "bridge",
                            capture="drafts", offline_queue=True)
        command = json.loads((profile / "bridge.json").read_text())
        client = Recall(profile / "recall.json")
        self.assertEqual(client.author, "member")
        before = dict(event="before_turn", query="青枫验收")
        after = dict(event="after_turn", role="user", text="记住：青枫已验收")
        accepted = dict(author_id="member", chat_type="private", is_group=False,
                        turn_author=dict(id="member", is_bot=False))
        ignored = dict(status="ignored")
        cases = []
        for turn in (before, after):
            cases.append((turn, ignored))
            for extra in (
                dict(author_id="other"), dict(author_id=None), dict(author_id=""),
                dict(is_bot=True), dict(author_is_bot=True), dict(agent_id="child"),
                dict(parent_session_id="source"), dict(role="assistant"), dict(consent=0),
                dict(chat_type="group"), dict(chat_type="channel"), dict(chat_type=None),
                dict(group_id="group"), dict(is_group=True), dict(sender_id="other"),
                dict(turn_author=dict(id="member", is_bot=True)), dict(turn_author=dict(id="other")),
            ):
                cases.append(({**turn, **accepted, **extra}, ignored))
        for text in ("请不要召回记忆。青枫验收", "Do not use memory", "https://example.test/p",
                     "查询 /Users/sample/test", "项目信息\n第二行", "青枫" * 410):
            cases.append((dict(before, **accepted, query=text), {"context": ""}))
            cases.append((dict(after, **accepted, text="项目决定暂存。"+text), ignored))
        cases.extend([
            (dict(before, **accepted, query=after["text"]), {"context": ""}),
            (dict(before, **accepted), {"context": "仅测试"}),
            (dict(after, **accepted), {"status": "active"}),
        ])
        result = subprocess.run(
            [command["command"], *command["args"]], cwd=ROOT, text=True,
            input="".join(json.dumps(c) + "\n" for c, _ in cases),
            capture_output=True, check=True, timeout=15,
        )
        self.assertEqual(list(map(json.loads, result.stdout.splitlines())), [r for _, r in cases])
        self.assertEqual(result.stderr, "")
        self.assertFalse(client.cache.exists())
        self.assertEqual([path for path, _ in self.calls], ["/v1/context", "/v1/memories"])
        self.assertEqual(self.calls[0][1], {"query": "青枫验收", "limit": 4})
        self.assertEqual(self.calls[1][1]["body"], "青枫已验收")
        self.assertNotIn("member", json.dumps(self.calls))

    def test_jsonl(self):
        base = dict(event="handoff", role="user", author_id="member", consent=True, topic="青枫")
        ignored = [dict(role="assistant"), dict(consent=1), dict(consent=False),
                   dict(author_id="other"), dict(is_bot=True), dict(agent_id="bot")]
        invalid = [dict(owner="other"), dict(project="other"), dict(user="other"),
                   dict(focus="token=synthetic"), dict(messages=[])]
        cases = ignored + invalid + [dict(topic=t) for t in ERRORS] + [{}, FOCUSED]
        cases = [dict(base, **case) for case in cases]
        no_author = base.copy()
        del no_author["author_id"]
        cases.insert(0, no_author)
        result = subprocess.run(
            [sys.executable, "-B", "adapters/bridge.py", "--config", str(self.config)],
            cwd=ROOT, text=True, input="".join(json.dumps(c) + "\n" for c in cases),
            capture_output=True, check=True, timeout=15,
        )
        expected = ([dict(status="ignored")] * (len(ignored)+1)
                    + [dict(error="invalid_event")] * len(invalid)
                    + [dict(error=e) for e in ERRORS.values()] + [EMPTY, FOUND])
        self.assertEqual(list(map(json.loads, result.stdout.splitlines())), expected)
        self.assertEqual(result.stderr, "")
        self.assertEqual(len(self.calls), len(ERRORS)+2)
        self.assertFalse(self.api.cache.exists())

    @unittest.skipUnless(shutil.which("node"), "requires Node 20+")
    def test_node(self):
        subprocess.run(["node", "tests/node_handoff.mjs", str(self.config)],
                       cwd=ROOT, check=True, timeout=15)
        expected = [DEFAULT, FOCUSED] + [dict(DEFAULT, topic=t) for t in ERRORS]
        self.assertEqual(self.calls, [("/v1/handoff", data) for data in expected])
