"""Synthetic desktop metadata and Git control files. No real checkout or service access."""
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError

from adapters import Recall, codex_hook
from adapters.recall import activity, delivery, learning
from adapters.recall.client import _START_NOTICE


def context(*items):
    return dict(text=_START_NOTICE + json.dumps(items, ensure_ascii=False), items=list(items))


class BranchBridge(TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = home
        self.project = home / "private-project"
        self.git = self.project / ".git"
        for name in ("refs", "objects"):
            (self.git / name).mkdir(parents=True)
        self.head = self.git / "HEAD"
        self.select("feature/A")
        self.here = self.project / "nested"
        self.here.mkdir()
        self.profile = home / "recall.json"
        self.profile.write_text(json.dumps(dict(url="http://127.0.0.1:1", token="fake-credential",
            learning=True, learning_proof=secrets.token_hex(32), learning_identity="codex_desktop",
            codex_home=str(home), cwds=[str(self.project)])))
        self.profile.chmod(0o600)
        self.api = Recall(self.profile)
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(home), "GIT_DIR": "/ignored"}))
        with closing(sqlite3.connect(home / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id,source,thread_source,agent_path,attached_thread_parent_id,originator)")
            db.execute("INSERT INTO threads VALUES('test','vscode','user',NULL,NULL,'Codex Desktop')")
        self.enterContext(patch.object(delivery, "wake"))
        self.decision = dict(id="a"*32, revision=1, title="春水项目的试运行位置", content="春水项目的试运行位置为甲机",
                             source="fixture", kind="decision", updated="2026-12-16T08:00:00Z")
        self.preference = dict(self.decision, id="b"*32, title="周报的默认语言", content="周报的默认语言为中文",
                               kind="preference")

    def select(self, name):
        self.head.write_text("ref: refs/heads/" + name + "\n")

    def event(self, turn, message=None, **options):
        data = dict(session_id="test", turn_id=turn, cwd=str(self.here), branch="untrusted")
        if message is None:
            data.update(hook_event_name="Stop", stop_hook_active=False, last_assistant_message="收到。")
        else:
            data.update(hook_event_name="UserPromptSubmit", prompt=message)
        return codex_hook.run({**data, **options}, self.profile)

    def test_checkout_and_legacy_fallback(self):
        query = "继续春水"
        with patch.object(Recall, "request", return_value=context(self.decision)) as rpc:
            self.assertIn("甲机", str(self.event("first", query)))
            rpc.assert_called_once_with("context", dict(query=query, limit=4, branch="feature/A"), timeout=1.8)
            for i, value in enumerate(("feature/B", "feature/token-private", "fake-credential", "secret",
                                       "feature/../bad", "Users/name/file", "a" * 121)):
                self.select(value)
                result = self.event("unsafe-" + str(i), query)
                self.assertEqual(rpc.call_args.args[1].get("branch"), value if i == 0 else None)
                self.assertEqual(bool(result), i == 0)
            self.select("feature/A")
            rpc.return_value = context(dict(self.decision, title=self.decision["title"] + " · 分支 feature/B"))
            self.assertFalse(self.event("wrong-result", query))
            rpc.reset_mock()
            with patch.object(codex_hook, "_head", side_effect=AssertionError):
                self.assertFalse(self.event("blocked", "不要召回，继续春水"))
                self.assertFalse(self.event("child", query, is_subagent=True))
                self.assertFalse(self.event("other", query, cwd=str(self.home)))
                rpc.assert_not_called()
                rpc.return_value = context(self.preference)
                self.assertTrue(self.event("unknown", query, session_id="missing-metadata"))
                rpc.assert_called_once_with("context", dict(query=query, limit=4), timeout=1.8)
        bad = HTTPError("http://127.0.0.1", 422, "", {}, BytesIO(b"ignored"))
        with patch.object(Recall, "request", side_effect=[bad, context(self.decision, self.preference)]) as rpc:
            text = self.event("legacy", query)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("中文", text)
            self.assertNotIn("甲机", text)
            self.assertTrue(bad.fp.closed)
            self.assertEqual(rpc.call_count, 2)
            self.assertEqual(rpc.call_args.args[1], dict(query=query, limit=4))
            self.assertLess(rpc.call_args.kwargs["timeout"], 1.8)
        with patch.object(Recall, "request", side_effect=HTTPError("", 403, "", {}, None)) as rpc:
            self.assertFalse(self.event("denied", query))
            self.assertEqual(rpc.call_count, 1)

    def test_linked_checkout_timeout_and_change_during_read(self):
        marker = self.here / ".git"
        admin = self.git / "worktrees" / "separate"
        admin.mkdir(parents=True)
        marker.write_text("gitdir: " + str(admin) + "\n")
        (admin / "commondir").write_text("../..\n")
        (admin / "gitdir").write_text(str(marker) + "\n")
        self.head = admin / "HEAD"
        self.select("fix/B")
        self.assertEqual(codex_hook._checkout(self.api, str(self.here)), "fix/B")

        def switched(path, body, **options):
            self.assertEqual(body["branch"], "fix/B")
            self.select("fix/C")
            return context(self.decision)

        with patch.object(Recall, "request", side_effect=switched):
            self.assertFalse(self.event("changed", "继续春水"))
        for invalid in ("a" * 40, "ref: refs/tags/latest", "ref: refs/heads/feature/A\nsecret"):
            self.head.write_text(invalid)
            self.assertIsNone(codex_hook._checkout(self.api, str(self.here)))
        self.head.unlink()
        self.head.symlink_to(self.git / "HEAD")
        self.assertIsNone(codex_hook._checkout(self.api, str(self.here)))
        stuck = threading.Event()
        try:
            with patch.object(codex_hook, "_head", side_effect=lambda *_: stuck.wait(1)):
                self.assertIsNone(codex_hook._checkout(self.api, str(self.here)))
        finally:
            stuck.set()
        self.assertFalse(learning.branch_compatible("feature/A 和 feature/B", "feature/A"))
        self.assertFalse(learning.branch_compatible("分支 feature/a", "feature/A"))
        self.assertTrue(learning.branch_compatible("feature/A 分支测试通过", "feature/A"))

    def uploads(self, *, supported=True, policy="balanced"):
        sent = []

        def post(path, body=None, **options):
            if path == "learning/status":
                return dict(bound=True, verified=True, enabled=True, paused=False, channel="codex",
                            policy=policy, branch=supported, context_ref=True)
            self.assertEqual(path, "learning")
            self.assertNotIn(str(self.home), json.dumps(body))
            sent.append(body)
            return dict(status="queued", accepted=1)

        with patch.object(self.api, "request", side_effect=post):
            delivery.flush(self.api)
        return sent

    def test_replay_keeps_source_and_filters_uncertain_progress_only(self):
        plan, preference = "我确认春水项目先在甲机试运行。", "默认用中文输出周报。"
        mixed = plan + preference
        with patch.object(Recall, "request", return_value=context()):
            self.event("mixed", mixed)
            self.event("mixed")
            with patch.object(self.api, "request", side_effect=TimeoutError):
                self.assertEqual(delivery.flush(self.api), 1)
            with delivery._transaction(self.api) as db:
                db.execute("UPDATE jobs SET due=0")
            self.select("feature/B")
            uploaded, = self.uploads()
            self.assertEqual(uploaded["branch"], "feature/A")
            self.assertEqual(uploaded["items"], learning.extract(mixed))
            for item, expected in zip(uploaded["items"], (True, False)):
                self.assertEqual(learning.branch_stage(**item), expected)
            self.event("changed", mixed)
            self.select("feature/A")
            self.event("changed")
            self.event("changed")
            self.event("mismatch", "我确认春水项目 feature/B 分支测试通过。")
            self.event("mismatch", last_assistant_message="春水项目已发布。")
            self.select("feature/token-hidden")
            self.event("unsafe", mixed)
            self.event("unsafe")
            self.select("feature/A")
            self.event("old", mixed)
            self.event("old")
            self.event("old-only", "记住，春水项目已通过测试。")
            ordinary = self.uploads(supported=False)
            self.assertEqual(len(ordinary), 3)
            for entry in ordinary:
                self.assertNotIn("branch", entry)
                self.assertEqual(entry["items"], learning.extract(preference))
            self.event("explicit", "记住，春水项目已通过测试。")
            entry, = self.uploads(policy="explicit")
            self.assertEqual(entry["branch"], "feature/A")
            self.assertNotIn(b"feature/token-hidden", delivery._location(self.api).read_bytes())
        report = activity.snapshot(self.api)
        self.assertGreaterEqual(report["detail"]["branch_uncertain"], 3)
        self.assertEqual(report["detail"]["branch_unsupported"], 2)
        self.assertFalse(report["counts"]["pending"])
        for word in (str(self.home), "feature/", "春水"):
            self.assertNotIn(word, str(report))

    def test_reference_cannot_move_between_checkouts(self):
        change = "试运行改在乙机，甲机方案作废。"
        for name in ("same", "missing", "different"):
            item = dict(self.decision)
            if name != "missing":
                item["title"] += " · 分支 feature/A"
            with patch.object(Recall, "request", return_value=context(item)):
                self.assertTrue(self.event(name + "-read", "继续春水"))
                if name == "different":
                    self.select("feature/B")
                self.event(name, change)
                self.event(name)
                sent, = self.uploads()
                self.assertEqual(sent["branch"], "feature/B" if name == "different" else "feature/A")
                self.assertEqual(sent.get("context_ref"), dict(note="a"*32, revision=1) if name == "same" else None)

    def test_only_paired_learning_sends_branch(self):
        settings = json.loads(self.profile.read_text())
        for enabled, proof in ((False, True), (False, False), (True, False)):
            current = dict(settings, learning=enabled)
            if not proof:
                current.pop("learning_proof")
            self.profile.write_text(json.dumps(current))
            with patch.object(Recall, "request", return_value=context(self.preference)) as rpc:
                self.assertTrue(self.event(f"plain-{enabled}-{proof}", "继续春水"))
                rpc.assert_called_once_with("context", dict(query="继续春水", limit=4), timeout=1.8)

    def test_completed_correction_survives_end_before_dispatch(self):
        import automatic

        record = dict(self.decision, title=self.decision["title"] + " · 分支 feature/A",
                      client="fixture", excerpt=self.decision["content"], _release_note="尚无上线证据")
        with patch.object(Recall, "request", return_value=automatic.render_context([record])):
            self.assertTrue(self.event("read", "继续春水"))
            self.event("edit", "试运行改在乙机，甲机方案作废。")
            self.event("edit")
            self.event("end", hook_event_name="SessionEnd", reason="other")
            self.select("feature/B")
            sent, = self.uploads()
            self.assertEqual(sent["branch"], "feature/A")
            self.assertEqual(sent["context_ref"], dict(note="a"*32, revision=1))
            self.assertFalse(self.uploads())
