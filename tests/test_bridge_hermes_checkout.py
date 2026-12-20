"""Native callbacks in private synthetic homes. No real Git or host configuration."""
from contextlib import chdir
import json
import secrets
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from adapters.recall import activity, checkout, delivery
from test_bridge_branch import context


class LocalCheckout(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "synthetic"
        for folder in ("refs", "objects"):
            (self.root / ".git" / folder).mkdir(parents=True)
        self.head = self.root / ".git/HEAD"
        self.head.write_text("ref: refs/heads/feature/A\n")
        self.enterContext(chdir(self.root))
        self.enterContext(patch.object(delivery, "wake"))
        self.cfg = self.base / "recall.json"
        self.options = dict(url="http://127.0.0.1:1", token="fixture", cwds=[str(self.root)],
                            learning=True, learning_proof=secrets.token_hex(32))
        self.plan = "我确认春水项目先在甲机试运行。"
        self.item = dict(id="b"*32, revision=1, title="春水项目的试运行位置 · 分支 feature/A",
                         content="春水项目的试运行位置为甲机", kind="decision",
                         source="fixture", updated="2026-12-16T00:00:00Z")

    def provider(self, **kwargs):
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        self.cfg.write_text(json.dumps(self.options))
        self.cfg.chmod(0o600)
        p = RecallProvider()
        p.initialize("synthetic", hermes_home=self.base, platform=kwargs.pop("platform", "cli"), **kwargs)
        return p

    def posted(self, api, support=True):
        sent = []

        def request(path, body=None, **kwargs):
            if path == "learning/status":
                return dict(enabled=True, verified=True, bound=True, paused=False, channel="hermes",
                            policy="balanced", branch=support, context_ref=True)
            self.assertEqual(path, "learning")
            self.assertNotIn(str(self.root), str(body))
            sent.append(body)
            return dict(status="queued", accepted=1)

        with patch.object(api, "request", side_effect=request):
            delivery.flush(api)
        return sent

    def test_capture_time_replay_and_correction(self):
        p = self.provider()
        query = "继续春水"
        p.on_turn_start(1, query, cwd="/synthetic/other")
        with patch.object(p.api, "request", return_value=context(self.item)) as send:
            self.assertIn("甲机", p.prefetch(query))
            send.assert_called_once_with("context", dict(query=query, limit=4, branch="feature/A"), timeout=1.8)
        change = "试运行改在乙机，甲机方案作废。"
        p.on_turn_start(2, change, cwd="/synthetic/other")
        self.assertTrue(p.sync_turn(change, "收到。", session_id=p.session))
        p.on_session_end([])
        p.on_session_end([])
        self.head.write_text("ref: refs/heads/fix/B\n")
        sent, = self.posted(p.api)
        self.assertEqual(sent["branch"], "feature/A")
        self.assertEqual(sent["context_ref"], dict(note="b"*32, revision=1))
        self.assertFalse(self.posted(p.api))
        self.assertFalse(p.sync_turn(change, "收到。", session_id=p.session))

    def test_switch_during_prefetch_and_old_service(self):
        p = self.provider()
        p.on_turn_start(1, "继续春水")

        def switched(*args, **kwargs):
            self.head.write_text("ref: refs/heads/fix/B\n")
            return context(self.item)

        with patch.object(p.api, "request", side_effect=switched):
            self.assertFalse(p.prefetch("继续春水"))
        p.on_turn_start(2, self.plan)
        self.head.write_text("ref: refs/heads/fix/C\n")
        self.assertFalse(p.sync_turn(self.plan, "收到。"))
        p.on_turn_start(3, self.plan)
        self.assertTrue(p.sync_turn(self.plan, "收到。"))
        self.assertFalse(self.posted(p.api, support=False))
        detail = activity.snapshot(p.api)["detail"]
        self.assertGreater(detail["branch_uncertain"], 0)
        self.assertGreater(detail["branch_unsupported"], 0)

    def test_unapproved_directory_cannot_be_supplied_by_turn(self):
        p = self.provider()
        with chdir(self.base):
            p.on_turn_start(1, self.plan, workspace=str(self.root), branch="feature/A")
            self.assertFalse(p.sync_turn(self.plan, "收到。"))
        self.assertFalse(self.posted(p.api))

    def test_never_probe_denied_or_gateway_or_legacy_profiles(self):
        with patch.object(checkout, "local", side_effect=AssertionError):
            p = self.provider()
            for flags in (dict(is_group=True), dict(is_subagent=True), dict(author_is_bot=True)):
                p.on_turn_start(1, self.plan, **flags)
                self.assertFalse(p.ready)
            p.on_turn_start(2, "这轮不要记忆。")
            self.assertFalse(p.ready)
            self.options.update(author_id="one")
            p = self.provider(platform="qqbot", chat_type="dm", user_id="one")
            p.on_turn_start(3, self.plan, author_id="one")
            self.assertTrue(p.ready)
            del self.options["author_id"], self.options["cwds"]
            p = self.provider()
            p.on_turn_start(4, self.plan)
            self.assertTrue(p.ready)
