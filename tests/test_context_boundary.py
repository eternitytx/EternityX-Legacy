"""Trust the returned visible version, never an unverified abbreviated correction."""

import unittest

import test_bridge_v2 as fixture
from adapters import Recall
from adapters.recall import delivery
from test_bridge_v2 import until


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        lab = fixture.LearningPair()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        for name in ("hermes", "codex", "store", "event", "manage"):
            setattr(self, name, getattr(lab, name))

    def begin(self):
        p = self.hermes
        plan = "我确认青枫项目先在甲机试运行。"
        p.on_turn_start(1, plan)
        self.assertTrue(p.sync_turn(plan, "收到。", session_id=p.session))
        delivery.flush(p.api)
        until(lambda: any(r["status"] == "added" for r in self.manage()["items"]))
        seen = self.event("start", "继续青枫")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("甲机", seen)
        self.event("start")
        with self.store.db() as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM learn_context_refs WHERE event=''").fetchone()[0], 1
            )

    def finish(self):
        self.event("next", "试运行改在乙机，甲机方案作废。")
        self.event("next")
        # The CLI may close the app-server before the detached worker uploads
        # a completed turn. Its one-time correction must survive that boundary.
        self.event("next", hook_event_name="SessionEnd", reason="other")
        delivery.flush(Recall(self.codex))
        until(
            lambda: (
                len(self.manage()["items"]) == 2
                and self.manage()["items"][0]["status"] not in {"queued", "running"}
            )
        )
        return self.manage()["items"][0]

    def test_confirmed_previous_reference(self):
        self.begin()
        new = self.finish()
        self.assertEqual((new["status"], new["revision"], new["previous_revision"]), ("updated", 2, 1))
        self.assertEqual(new["evidence"], "试运行改在乙机，甲机方案作废。")
        self.assertEqual(new["body"], "青枫项目的试运行位置为乙机")
        self.assertEqual(new["channel"], "codex")
        self.manage("undo", ids=[new["id"]])
        self.hermes.on_session_switch("new")
        self.hermes.on_turn_start(1, "继续青枫")
        self.assertIn("甲机", self.hermes.prefetch("继续青枫"))

    def test_expired_server_reference_never_updates(self):
        self.begin()
        with self.store.db(True) as db:
            db.execute("UPDATE learn_context_refs SET seen=0")
        self.assertEqual(self.finish()["status"], "pending")
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT max(revision) FROM notes").fetchone()[0], 1)
