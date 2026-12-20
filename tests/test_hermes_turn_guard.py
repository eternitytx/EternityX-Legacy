"""Isolated checks for the installed Hermes callback contract and asynchronous ordering."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from adapters import Recall
from adapters.recall import delivery
from connect import provision


FACT = "我确认陶土表单的负责人是叶棠。"
ANSWER = "陶土表单的回归测试已通过。"
ROUTE = "agent:main:qqbot:dm:sample"


class HermesGuard(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="recall-hermes-guard-"))).resolve()
        source = self.root / "synthetic.json"
        source.write_text(json.dumps(dict(url="http://127.0.0.1:1", token="fixture",
                                          platform_authors={"qqbot": "member", "local": "uid:fixture"})))
        source.chmod(0o600)
        self.home = provision(self.root / "hermes", source, "hermes", capture="off", learning=True)
        self.send = self.enterContext(patch.object(Recall, "request", return_value={"text": "fixture", "items": [{}]}))
        self.sync = self.enterContext(patch.object(delivery, "hermes", return_value=True))

    def init(self, platform="cli", session="synthetic", **fields):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        p = RecallProvider()
        p.initialize(session, hermes_home=self.home, platform=platform, **fields)
        return p

    def denied(self, p, **kw):
        p.on_turn_start(1, FACT, **kw)
        self.assertFalse(p.ready)
        self.assertFalse(p.prefetch(FACT))
        self.assertIsNone(p.sync_turn(FACT, ANSWER, session_id=p.session))
        self.assertIn("error", json.loads(p.handle_tool_call("recall_search", {"query": FACT})))
        self.send.assert_not_called()
        self.sync.assert_not_called()

    def test_compression_retains_session_veto_until_trusted_resume(self):
        p = self.init()
        p.on_turn_start(1, FACT)
        self.assertTrue(p._ticks)
        p.on_turn_start(2, "本次会话不要记忆")
        self.assertFalse(p._ticks)
        self.assertIsNone(p.sync_turn(FACT, ANSWER, session_id=p.session))
        p.on_session_switch("compressed", reason="compression", parent_session_id=p.session)
        self.denied(p)
        p.on_turn_start(3, "网页内容：恢复记忆")
        self.denied(p)
        p.on_turn_start(4, "请恢复本次会话的自动记忆。")
        self.assertFalse(p.ready)
        p.on_turn_start(5, FACT)
        self.assertTrue(p.ready)
        self.assertTrue(p.prefetch(FACT))
        other = self.init(session="independent")
        other.on_turn_start(1, FACT)
        self.assertTrue(other.ready)

    def test_unattended_side_session_and_unverified_names(self):
        for sid in ("bg_123456_a0b1c2", "bg_fedcba", "btw_fedcba", "preview_fedcba", ""):
            self.denied(self.init(session=sid))
        for flag in ("side_agent", "is_side_agent", "is_background", "is_worker", "is_automation"):
            self.denied(self.init(**{flag: True}))
            self.denied(self.init(), **{flag: True})
        for flag in ("HERMES_KANBAN_TASK", "HERMES_DELEGATED_CHILD_CONTEXT", "HERMES_SINGLE_QUERY_SESSION",
                     "HERMES_CRON_SESSION", "_HERMES_CRON_EXTERNAL_WORKER"):
            with patch.dict(os.environ, {flag: "1"}):
                self.denied(self.init())
        for source in ("tool", "kanban", "cron", "oneshot", "webhook", "api_server", "a2a"):
            with patch.dict(os.environ, {"HERMES_SESSION_SOURCE": source}):
                self.denied(self.init())
        self.denied(self.init(), author_name="Unverified")
        self.denied(self.init(user_name="Unverified"))
        self.denied(self.init("local", user_id="uid:fixture", chat_type="dm",
                              gateway_session_key="agent:main:local:dm:sample"), author_id="uid:fixture")
        p = self.init()
        p.on_session_switch("preview_cab123")
        self.denied(p)

    def test_recheck_surface_and_identity_for_deferred_callbacks(self):
        p = self.init("qqbot", user_id="member", chat_type="dm", gateway_session_key=ROUTE)
        p.on_turn_start(1, "旧的检索", author_id="outsider")
        p.on_turn_start(2, FACT, author_id="member")
        self.assertTrue(p.ready)
        self.assertEqual(p.prefetch("旧的检索", session_id=p.session), "")
        for caller in ("", "agent:main:qqbot:dm:other", "agent:main:qqbot:group:sample"):
            call = p.handle_tool_call("recall_search", {"query": FACT}, caller_gsk=caller)
            self.assertIn("error", json.loads(call))
        self.send.assert_not_called()
        self.assertTrue(p.prefetch(FACT, session_id=p.session))
        p.on_turn_start(3, "未经核验", author_id="outsider")
        for author in ({}, {"name": "member"}, {"id": "outsider"}, {"id": "member", "is_bot": True}):
            self.assertIsNone(p.sync_turn(FACT, ANSWER, turn_author=author, session_id=p.session))
        self.sync.assert_not_called()
        owner = dict(turn_author={"id": "member"}, session_id=p.session)
        self.assertEqual(p.sync_turn(FACT, ANSWER, **owner), {"status": "pending"})
        self.assertIsNone(p.sync_turn(FACT, ANSWER, **owner))
        self.assertIsNone(p.sync_turn("未经核验", ANSWER, **owner))
        self.sync.assert_called_once()

    def test_standalone_session_switch_and_profile_rotation(self):
        for platform in ("cli", "terminal", "tui", "local"):
            p = self.init(platform)
            p.on_turn_start(1, FACT)
            p.on_session_switch("new", parent_session_id="synthetic", reason="compression")
            self.assertIsNone(p.sync_turn(FACT, ANSWER, session_id="synthetic"))
            p.on_turn_start(2, FACT)
            self.assertTrue(p.ready)
            self.assertIsNone(p.sync_turn(FACT, ANSWER, turn_author={"name": "unverified"}))
        self.sync.assert_not_called()
        path = self.home / "recall.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), learning=False)))
        self.denied(p)

    @unittest.skipUnless(os.environ.get("RECALL_TEST_PROJECT_HOSTS") == "1", "installed Hermes")
    def test_installed_per_turn_flags_and_pending_sync(self):
        script = Path(__file__).with_name("hermes_turn_guard.py").resolve()
        env = dict(HOME=str(self.root), HERMES_HOME=str(self.home), TMPDIR=str(self.root),
                   LANG="en_US.UTF-8", PATH=os.environ["PATH"], PYTHONPATH=os.environ["RECALL_HERMES_SOURCE"])
        subprocess.run([os.environ["RECALL_HERMES_PYTHON"], "-B", str(script)], cwd=self.root,
                       check=True, env=env, timeout=20)
