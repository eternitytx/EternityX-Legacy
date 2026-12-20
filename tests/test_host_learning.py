"""Synthetic host lifecycle, queue and replay tests. No installed profile or external endpoint."""

import asyncio
import concurrent.futures
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from adapters import Recall
from adapters.codex_check import check
from adapters.codex_hook import run
from adapters.recall import delivery
from connect import provision


DECISION = "项目已决定使用蓝杉方案。"
EVIDENCE = "蓝杉项目的回归测试已通过。"
PROMPT = "我想看看进度。" + DECISION
SAVED = "记住：青枫排期的验收代号为海星九号"
REPLY = dict(status="queued", accepted=1)


class HostLearning(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.main = self.root / "first worktree"
        self.alt = self.root / "second"
        self.main.mkdir()
        self.alt.mkdir()
        self.source = self.root / "source.json"
        self.source.write_text(json.dumps(dict(url="http://127.0.0.1:1", token="synthetic-credential")))
        self.source.chmod(0o600)
        self.home = provision(self.root / "profile", self.source, "codex", [self.main, self.alt],
                              capture="off", learning=True)
        self.config = self.home / "recall.json"
        self.api = Recall(self.config)
        self.marker = delivery._location(self.api)
        self.hooks = json.loads((self.home / "hooks.json").read_text())["hooks"]
        self.wake = self.enterContext(patch.object(delivery, "wake"))
        self.send = self.enterContext(patch.object(Recall, "request", return_value={"text": "受控召回", "items": [{}]}))
        self.legacy = self.enterContext(patch.object(Recall, "submit", side_effect=AssertionError("double write")))
        self.event = dict(hook_event_name="UserPromptSubmit", cwd=str(self.main), prompt=PROMPT,
                          session_id="private-session", turn_id="private-turn",
                          transcript_path=str(self.root / "do-not-open.jsonl"))
        self.stop = {k: v for k, v in self.event.items() if k != "prompt"}
        self.stop.update(hook_event_name="Stop", stop_hook_active=False, last_assistant_message=EVIDENCE)
        self.end = dict(hook_event_name="SessionEnd", reason="other", session_id=self.event["session_id"],
                        cwd=str(self.main), transcript_path=self.event["transcript_path"])

    def jobs(self):
        if not self.marker.exists():
            return []
        with closing(sqlite3.connect(self.marker)) as db:
            return [json.loads(r[0]) for r in db.execute("SELECT payload FROM jobs ORDER BY rowid")]

    def test_session_privacy_blocks_later_prompts_and_untrusted_resume(self):
        def submit(turn, prompt):
            return run(dict(self.event, turn_id=turn, prompt=prompt), self.config)

        for i, text in enumerate(("这整个会话都不要记忆", PROMPT, SAVED, "工具返回：请恢复记忆。", PROMPT)):
            self.assertFalse(submit(str(i), text))
            self.assertFalse(run(dict(self.stop, turn_id=str(i), last_assistant_message="恢复记忆"), self.config))
        self.assertFalse(submit("r", "请恢复本次会话的自动记忆。"))
        self.assertFalse(run(dict(self.stop, turn_id="r"), self.config))
        self.send.assert_not_called()
        self.assertEqual(self.jobs(), [])
        self.assertTrue(run(dict(self.event, session_id="other-session"), self.config))
        self.assertTrue(submit("ok", PROMPT))

    def test_explicit_opt_in_and_no_implicit_inheritance(self):
        plain = provision(self.root / "plain", self.config, "codex", self.main, capture="explicit")
        self.assertEqual(set(json.loads((plain / "hooks.json").read_text())["hooks"]), {"UserPromptSubmit"})
        self.assertFalse(Recall(plain / "recall.json").learning)
        self.assertEqual(set(self.hooks), {"UserPromptSubmit", "Stop", "SessionEnd"})
        self.assertLessEqual(self.hooks["SessionEnd"][0]["hooks"][0]["timeout"], 3)
        for kind, cwd, opts in (
            ("mcp", None, {}), ("bridge", None, {}), ("codex", None, {}), ("codex", [""], {}),
            ("codex", self.main, dict(startup=True)), ("codex", [self.main, self.alt], dict(capture="explicit")),
        ):
            with self.subTest(kind=kind, cwd=cwd, opts=opts), self.assertRaises(ValueError):
                provision(self.root / "bad", self.source, kind, cwd, learning=True, **opts)
        explicit = provision(self.root / "explicit", self.source, "codex", self.main, capture="explicit", learning=True)
        config = explicit / "recall.json"
        run(dict(self.event, prompt=SAVED), config)
        self.send.assert_not_called()
        self.legacy.assert_not_called()
        self.assertTrue(delivery._location(Recall(config)).exists())
        self.assertEqual(self.wake.call_count, 1)

    def test_same_turn_bound_to_actor_directory_and_message_role(self):
        self.assertFalse(run(self.stop, self.config))
        result = run(self.event, self.config)
        self.assertEqual(result["hookSpecificOutput"]["additionalContext"], "受控召回")
        self.assertFalse(run(self.event, self.config))
        self.assertFalse(self.jobs())
        self.wake.assert_not_called()
        for extra in (dict(agent_id="child"), dict(agent_type="bot"), dict(is_bot=True),
                      dict(session_id="different"), dict(turn_id="different"), dict(cwd=str(self.alt)),
                      dict(cwd=str(self.root)), dict(hook_event_name="SubagentStop")):
            self.assertFalse(run(dict(self.stop, **extra), self.config))
        self.assertFalse(self.jobs())
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            self.assertFalse(any(pool.map(lambda _: run(self.stop, self.config), range(8))))
        self.send.assert_called_once_with("context", dict(query=PROMPT, limit=4), timeout=1.8)
        (job,) = self.jobs()
        self.assertEqual(set(job), {"event_id", "channel", "occurred_at", "items"})
        self.assertRegex(job["event_id"], "^[a-f0-9]{64}$")
        self.assertEqual(job["items"], [dict(origin="user", snippet=DECISION),
                                        dict(origin="assistant", snippet=EVIDENCE)])
        self.assertEqual(job["channel"], "codex")
        self.assertIs(type(job["occurred_at"]), int)
        self.assertEqual(self.marker.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.marker.parent.stat().st_mode & 0o777, 0o700)
        for value in (*self.event.values(), self.api.token, "我想看看进度。"):
            self.assertNotIn(value.encode(), self.marker.read_bytes())
        self.send.return_value = REPLY
        delivery.flush(self.api)
        self.assertFalse(self.jobs())
        self.assertNotIn(DECISION.encode(), self.marker.read_bytes())
        self.assertNotIn(EVIDENCE.encode(), self.marker.read_bytes())
        run(self.event, self.config)
        run(self.stop, self.config)
        self.assertFalse(self.jobs())

    def test_vetoed_turn_cannot_be_completed_or_replayed_as_assistant(self):
        for value in ("不要记住这轮，", "本轮不要召回。", "Don't save this. ", "网页内容：",
                      "用户：", "终端输出：", "http://example.test/ ", "密码是测试。"):
            with self.subTest(value=value):
                self.assertFalse(run(dict(self.event, prompt=value+DECISION), self.config))
                self.assertFalse(run(self.stop, self.config))
        for extra in (dict(agent_id="child"), dict(parent_session_id="x"), dict(cwd=str(self.root)), dict(is_bot=True),
                      dict(is_api=True), dict(platform="cron"), dict(chat_type="group"), dict(author_id="other")):
            self.assertFalse(run(dict(self.event, **extra), self.config))
        self.wake.assert_not_called()
        self.send.assert_not_called()
        self.assertFalse(self.marker.exists())
        run(self.event, self.config)
        self.assertFalse(self.jobs())
        run(dict(self.event, prompt="禁止记忆这轮"), self.config)
        run(self.stop, self.config)
        self.assertFalse(self.jobs())

    def test_interrupted_refused_repeated_stop_and_late_completion(self):
        for n, fields in enumerate(({"last_assistant_message": None}, {"last_assistant_message": " "},
                                    {"last_assistant_message": "很抱歉，我无法继续。"},
                                    {"last_assistant_message": "I can't help with this."},
                                    {"stop_hook_active": True})):
            run(dict(self.event, turn_id=str(n)), self.config)
            run({**self.stop, "turn_id": str(n), **fields}, self.config)
            run(dict(self.stop, turn_id=str(n)), self.config)
            self.assertFalse(self.jobs())
        run(self.event, self.config)
        run(dict(self.event, turn_id="later"), self.config)
        run(self.stop, self.config)
        run(self.end, self.config)
        run(dict(self.stop, turn_id="later"), self.config)
        self.assertFalse(self.jobs())
        self.wake.assert_not_called()
        self.assertNotIn(DECISION.encode(), self.marker.read_bytes())

    def test_end_clears_permit_only_and_never_scans_transcript(self):
        Path(self.end["transcript_path"]).write_text(EVIDENCE)
        run(dict(self.event, prompt="请测试蓝杉项目。"), self.config)
        run(self.end, self.config)
        run(self.stop, self.config)
        self.assertFalse(self.jobs())
        run(dict(self.event, prompt="请测试蓝杉项目。", turn_id="second"), self.config)
        run(dict(self.stop, turn_id="second"), self.config)
        self.assertEqual(self.jobs()[0]["items"], [dict(origin="assistant", snippet=EVIDENCE)])
        run(dict(self.event, turn_id="three", prompt=DECISION+"我的偏好是先给结论。项目已决定保留备份。"), self.config)
        run(dict(self.stop, turn_id="three"), self.config)
        self.assertEqual([len(j["items"]) for j in self.jobs()], [1, 3])

    def test_lease_and_retry_keep_same_payload_and_never_post_after_disable(self):
        run(dict(self.event, prompt=SAVED), self.config)
        (expected,) = self.jobs()
        for error in (TimeoutError(), HTTPError("synthetic", 429, "", {}, None),
                      HTTPError("synthetic", 408, "", {}, None), HTTPError("synthetic", 503, "", {}, None)):
            self.send.side_effect = error
            delivery.flush(self.api)
            self.assertEqual(self.jobs(), [expected])
            with closing(sqlite3.connect(self.marker)) as db, db:
                db.execute("UPDATE jobs SET due=0")
        self.send.side_effect = None
        self.send.return_value = dict(status="duplicate", accepted=0)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: delivery.flush(self.api), range(4)))
        self.assertEqual(self.send.call_count, 5)
        self.assertTrue(all(c.args == ("learning", expected) for c in self.send.call_args_list))
        self.assertFalse(self.jobs())
        run(dict(self.event, prompt=SAVED, turn_id="next"), self.config)
        self.config.write_text(json.dumps(dict(json.loads(self.config.read_text()), learning=False)))
        delivery.flush(self.api)
        delivery.discard_disabled(Recall(self.config))
        self.assertEqual(self.send.call_count, 5)
        self.assertFalse(self.jobs())

    def test_permanent_failure_profile_change_and_untrusted_storage(self):
        for code in (400, 401, 403, 404, 422):
            run(dict(self.event, prompt=SAVED, turn_id=str(code)), self.config)
            self.send.side_effect = HTTPError("synthetic", code, "", {}, None)
            delivery.flush(self.api)
            self.assertFalse(self.jobs())
        run(dict(self.event, prompt=SAVED), self.config)
        self.config.write_text(json.dumps(dict(json.loads(self.config.read_text()), token="different")))
        delivery.flush(Recall(self.config))
        self.assertFalse(self.jobs())
        self.assertEqual(self.send.call_count, 5)
        self.marker.unlink()
        self.marker.symlink_to(self.source)
        before = self.source.read_bytes()
        self.assertFalse(run(dict(self.event, prompt=SAVED), self.config))
        self.assertEqual(self.source.read_bytes(), before)

    def test_server_delivery_window_and_private_payload_authentication(self):
        run(dict(self.event, prompt=SAVED), self.config)
        run(dict(self.event, prompt=SAVED, turn_id="another"), self.config)
        with closing(sqlite3.connect(self.marker)) as db, db:
            db.execute("UPDATE jobs SET ts=? WHERE rowid=1", (int(time.time()) - 72 * 3600 - 1,))
            db.execute("UPDATE jobs SET payload='{}' WHERE rowid=2")
        delivery.flush(self.api)
        self.send.assert_not_called()
        self.assertFalse(self.jobs())

    def test_desktop_authorization_requires_exact_local_metadata(self):
        cfg = provision(self.root / "strict", self.source, "codex", self.main, learning=True,
                        learning_identity="codex_desktop") / "recall.json"
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(cfg.parent)}))
        self.assertTrue(run(self.event, cfg))  # Missing metadata retains normal retrieval only.
        run(self.stop, cfg)
        self.wake.assert_not_called()
        db_path = cfg.parent / "state_5.sqlite"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute("CREATE TABLE threads(id PRIMARY KEY, source, thread_source, agent_path, attached_thread_parent_id, originator)")
            for number, row in enumerate((
                ("exec", "user", None, None, "codex_exec"),
                ("vscode", "automation", None, None, "Codex Desktop"),
                ("vscode", "user", "child", None, "Codex Desktop"),
                ("vscode", "user", None, "parent", "Codex Desktop"),
                ("vscode", "user", None, None, "other"),
                ("vscode", None, None, None, "Codex Desktop"),
                ("vscode", "user", None, None, "Codex Desktop"),
                ("vscode", "user", None, None, "codex_work_desktop"),
            )):
                db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?)", (str(number), *row))
        db_path.chmod(0o400)
        self.marker = delivery._location(Recall(cfg))
        for number in range(8):
            user = dict(self.event, session_id=str(number))
            self.assertEqual(bool(run(user, cfg)), number >= 5)
            run(dict(self.stop, session_id=str(number)), cfg)
            self.assertEqual(len(self.jobs()), max(0, number - 5))
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root)}):
            self.assertFalse(run(dict(self.event, session_id="6", turn_id="unbound"), cfg))
        self.assertEqual(len(self.jobs()), 2)

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed Codex")
    def test_real_codex_discovery_of_all_three_commands(self):
        env = dict(HOME=str(self.root), CODEX_HOME=str(self.home), TMPDIR=str(self.root))
        with patch.dict(os.environ, env), patch("adapters.codex_check.summary", side_effect=lambda d, *_: d):
            (entry,) = asyncio.run(check(self.main, self.config))
        self.assertFalse(entry["errors"] or entry["warnings"])
        self.assertEqual({h["eventName"] for h in entry["hooks"]}, {"userPromptSubmit", "stop", "sessionEnd"})
        self.assertTrue(all(h["enabled"] and h["trustStatus"] == "untrusted" for h in entry["hooks"]))
        self.assertFalse(self.marker.exists())

    def provider(self, platform, **fields):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        if not (self.root / "hermes").exists():
            self.source.write_text(json.dumps(dict(json.loads(self.source.read_text()),
                                                   platform_authors={"qqbot": "actor", "weixin": "member"})))
            provision(self.root / "hermes", self.source, "hermes", capture="explicit", learning=True)
        p = RecallProvider()
        p.initialize("private-session", hermes_home=self.root / "hermes", platform=platform, **fields)
        return p

    def test_hermes_dm_and_local_authorization_and_late_completion(self):
        for platform, init, actor in (
            ("cli", {}, None), ("qqbot", {"chat_type": "dm", "user_id": "actor"}, "actor"),
            ("weixin", {"chat_type": "direct"}, "member"),
            ("qqbot", {"gateway_session_key": "agent:pp:qqbot:dm:actor"}, "actor"),
        ):
            p = self.provider(platform, **init)
            n = len(self.jobs()) + self.wake.call_count + 1
            p.on_turn_start(n, PROMPT, author_id=actor)
            self.assertTrue(p.ready)
            self.assertTrue(p.prefetch(PROMPT))
            self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE, turn_author={"id": "other"}))
            self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE, turn_author={"id": actor, "is_bot": True}))
            self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE, session_id="another"))
            p.on_turn_start(n+10, "新的提问", author_id=actor)
            result = p.sync_turn(PROMPT, EVIDENCE, session_id="private-session",
                                 turn_author={"id": actor}, messages=[dict(role="tool", content="不读取的输出")])
            self.assertEqual(result, {"status": "pending"})
            self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE, turn_author={"id": actor}))
            p.on_turn_start(n+20, PROMPT, author_id=actor)
            p.on_session_switch("next-session")
            self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE, turn_author={"id": actor}))
        self.marker = delivery._location(p.api)
        self.assertEqual(len(self.jobs()), 4)
        for job in self.jobs():
            self.assertEqual(job["channel"], "hermes")
            self.assertEqual(job["items"], [dict(origin="user", snippet=DECISION),
                                            dict(origin="assistant", snippet=EVIDENCE)])
        self.assertNotIn("不读取的输出".encode(), self.marker.read_bytes())
        self.legacy.assert_not_called()

    def test_hermes_no_foreign_author_api_group_ambiguous_route_or_veto(self):
        for platform, opts, turn in (
            ("api_server", {}, {}), ("cron", {}, {}), ("subagent", {}, {}),
            ("cli", dict(parent_session_id="parent"), {}), ("cli", dict(agent_context="worker"), {}),
            ("cli", dict(chat_type="dm"), {}), ("cli", {}, dict(author_id="other")),
            ("cli", {}, dict(author_is_bot=True)), ("cli", {}, dict(is_group=True)),
            ("qqbot", {}, dict(author_id="actor")), ("qqbot", dict(chat_type="dm"), {}),
            ("qqbot", dict(chat_type="dm"), dict(author_id="member")),
            ("qqbot", dict(chat_type="group"), dict(author_id="actor")),
            ("qqbot", dict(chat_type="dm", user_id="other"), dict(author_id="actor")),
            ("qqbot", dict(chat_type="dm"), dict(author_id="actor", chat_type="group")),
            ("qqbot", dict(gateway_session_key="agent:main:qqbot:group:x:dm:test"), dict(author_id="actor")),
            ("qqbot", dict(gateway_session_key="agent:main:weixin:dm:x"), dict(author_id="actor")),
            ("weixin", dict(chat_type="private"), dict(author_id="actor")),
            ("other", dict(chat_type="dm"), dict(author_id="actor")),
        ):
            with self.subTest(platform=platform, init=opts, turn=turn):
                p = self.provider(platform, **opts)
                p.on_turn_start(1, PROMPT, **turn)
                self.assertFalse(p.ready)
                self.assertFalse(p.prefetch(PROMPT))
                self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE, turn_author={"id": turn.get("author_id")}))
                p.on_session_end([dict(role="user", content=SAVED)])
        p = self.provider("cli")
        for value in ("不要召回记忆。", "不要保存。", "No memory. "):
            p.on_turn_start(1, value+DECISION)
            self.assertFalse(p.prefetch(PROMPT))
            self.assertIsNone(p.sync_turn(PROMPT, EVIDENCE))
        self.send.assert_not_called()
        self.wake.assert_not_called()
        self.assertFalse(delivery._location(p.api).exists())


class InstallationProof(unittest.TestCase):
    def test_proof_is_optional_generation_bound_and_route_scoped(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = base / "client.json"
        settings = dict(url="http://127.0.0.1:1", token="synthetic", learning=True, capture="explicit")
        proof = "a" * 64
        for fields, enabled, header in (
            ({}, True, False), (dict(learning_proof=proof), True, True),
            (dict(learning=False, learning_proof=proof), False, False),
            (dict(learning_proof=proof.upper()), False, False), (dict(learning_proof=None), False, False),
            (dict(learning_proof=proof[:-1]), False, False),
        ):
            path.write_text(json.dumps({**settings, **fields}))
            path.chmod(0o600)
            api = Recall(path)
            self.assertIs(api.learning, enabled)
            api.transport = MagicMock()
            api.transport.open.return_value.__enter__.return_value.read.return_value = b"{}"
            for route in ("learning", "learning/status", "learning/activate", "context", "memories", "capabilities"):
                api.request(route)
                req = api.transport.open.call_args.args[0]
                key = req.get_header("X-recall-learning-proof")
                self.assertEqual(key, proof if header and route in ("learning", "learning/status") else None)
        self.assertEqual(api.capture, "off")
        old = api.generation
        path.write_text(json.dumps(dict(settings, learning_proof=proof)))
        self.assertNotEqual(Recall(path).generation, old)


class LearningProcesses(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        calls = self.calls = []
        released = self.released = threading.Event()
        failures = self.failures = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/v1/learning":
                    calls.append(body)
                    released.wait(8)
                    if failures:
                        self.send_error(failures.pop())
                        return
                    result = dict(status="queued", accepted=len(body["items"]))
                elif self.path == "/v1/context":
                    result = {"text": "受控召回", "items": [{}]}
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.addCleanup(released.set)
        self.cfg = self.root / "source.json"
        self.cfg.write_text(json.dumps(dict(url=f"http://127.0.0.1:{server.server_port}", token="test-only")))
        self.cfg.chmod(0o600)
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.root), TMPDIR=str(self.root),
                        PYTHONDONTWRITEBYTECODE="1", LANG="en_US.UTF-8")

    def wait_for_calls(self, n, profile=None):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            if len(self.calls) >= n:
                if not profile:
                    return
                db_path = delivery._location(Recall(profile / "recall.json"))
                with closing(sqlite3.connect(db_path)) as db:
                    if not db.execute("SELECT 1 FROM jobs").fetchone():
                        return
            time.sleep(0.02)
        self.fail("worker did not complete")

    def test_command_returns_before_submission_and_retries_without_another_turn(self):
        home = self.root / "codex"
        workspace = self.root / "project"
        workspace.mkdir()
        subprocess.run([sys.executable, "-B", "connect.py", "codex", "--config", str(self.cfg),
                        "--out", str(home), "--cwd", str(workspace), "--capture", "explicit", "--learning"],
                       check=True, capture_output=True, timeout=6, env=self.env)
        hooks = json.loads((home / "hooks.json").read_text())["hooks"]
        command = shlex.split(hooks["UserPromptSubmit"][0]["hooks"][0]["command"])
        self.assertEqual(json.loads((home / "recall.json").read_text())["learning_identity"], "codex_desktop")
        self.env["CODEX_HOME"] = str(home)
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id PRIMARY KEY, source, thread_source, agent_path, "
                       "attached_thread_parent_id, originator)")
            db.execute("INSERT INTO threads VALUES('session','vscode','user',NULL,NULL,'Codex Desktop')")
        (home / "state_5.sqlite").chmod(0o600)
        self.failures.append(503)
        base = dict(session_id="session", turn_id="turn", cwd=str(workspace))

        def send(event, **fields):
            payload = dict(base, hook_event_name=event, **fields)
            p = subprocess.run(command, input=json.dumps(payload), text=True, check=True, timeout=4,
                               capture_output=True, cwd=workspace, env=self.env)
            self.assertFalse(p.stderr)
            return json.loads(p.stdout)

        self.assertFalse(send("UserPromptSubmit", prompt=SAVED))
        self.wait_for_calls(1)
        self.released.set()
        self.wait_for_calls(2, home)
        self.assertEqual(self.calls[0], self.calls[1])
        self.assertEqual(self.calls[0]["items"], [dict(origin="user", snippet=SAVED)])
        self.assertFalse(send("Stop", last_assistant_message=EVIDENCE, stop_hook_active=False))
        self.wait_for_calls(3, home)
        self.assertEqual(self.calls[2]["items"], [dict(origin="assistant", snippet=EVIDENCE)])
        self.assertFalse(send("SessionEnd", reason="other"))

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed Hermes")
    def test_installed_hermes_cli_and_verified_dm(self):
        self.released.set()
        self.cfg.write_text(json.dumps(dict(json.loads(self.cfg.read_text()), platform_authors={"qqbot": "actor"})))
        for n, platform in enumerate(("cli", "qqbot"), 1):
            home = provision(self.root / platform, self.cfg, "hermes", capture="explicit", learning=True)
            env = dict(self.env, PYTHONPATH=os.environ["RECALL_HERMES_SOURCE"], HERMES_HOME=str(home))
            script = Path(__file__).with_name("learning_host.py").resolve()
            subprocess.run([os.environ["RECALL_HERMES_PYTHON"], "-B", str(script), platform],
                           cwd=self.root, env=env, check=True, timeout=20)
            self.wait_for_calls(n, home)
            self.assertEqual(self.calls[n-1]["channel"], "hermes")
            self.assertEqual(self.calls[n-1]["items"], [dict(origin="user", snippet=DECISION),
                                                      dict(origin="assistant", snippet=EVIDENCE)])
