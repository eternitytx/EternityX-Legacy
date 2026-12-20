"""Activity detail stays local. All identities and session metadata are synthetic."""
from contextlib import closing
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from adapters import Recall
from adapters.recall import activity
import test_bridge_branch as branch
import test_bridge_hermes_checkout as hermes


class CallbackDiagnostics(TestCase):
    def lab(self, cls):
        fixture = cls()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_desktop_metadata_and_missing_ids_never_grant_learning(self):
        lab = self.lab(branch.BranchBridge)
        path = lab.home / "state_5.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            for session, kind, child in (("partial", None, None), ("child", "user", "agent"),
                                         ("rejected", "automation", None)):
                db.execute("INSERT INTO threads VALUES(?,'vscode',?,?,NULL,'Codex Desktop')",
                           (session, kind, child))
        text = "我确认春水项目先在甲机试运行。"
        with patch.object(Recall, "request", return_value=branch.context()):
            lab.event("", text, session_id="")  # No activity for a kit probe.
            lab.event("", text)
            lab.event("sample", text, session_id="")
            for session in ("absent", "partial", "child", "rejected"):
                lab.event("sample", text, session_id=session)
            path.unlink()
            lab.event("sample", text)
            path.touch()
            lab.event("sample", text)
        snapshot = activity.snapshot(lab.api)
        self.assertEqual(snapshot["detail"], dict(missing_turn=1, missing_session=1, metadata_absent=1,
                         metadata_no_row=1, metadata_incomplete=1, metadata_child=1, metadata_rejected=1,
                         metadata_query=1))
        counts = snapshot["counts"]
        self.assertEqual((counts["identity"], counts["started"], counts["queued"], counts["waiting"]),
                         (8, 8, 0, 0))
        self.assertNotIn("metadata", activity.header(lab.api))
        for secret in (text, str(lab.home), "sample", lab.api.token):
            self.assertNotIn(secret, str(snapshot))

    def test_late_interrupted_stop_cannot_destroy_completed_correction(self):
        lab = self.lab(branch.BranchBridge)
        item = dict(lab.decision, title=lab.decision["title"] + " · 分支 feature/A")
        with patch.object(Recall, "request", return_value=branch.context(item)):
            lab.event("read", "继续春水")
            lab.event("edit", "试运行改在乙机，甲机方案作废。")
            lab.event("edit")
            lab.event("edit", last_assistant_message="")
            lab.event("", hook_event_name="SessionEnd", reason="other")
        sent, = lab.uploads()
        self.assertEqual(sent["context_ref"], dict(note=item["id"], revision=1))
        self.assertEqual(activity.snapshot(lab.api)["detail"]["ended"], 1)

    def test_hermes_end_without_completion_never_invents_a_turn(self):
        lab = self.lab(hermes.LocalCheckout)
        p = lab.provider()
        p.on_turn_start(1, lab.plan)
        p.on_session_end([{"role": "user", "content": lab.plan}])
        p.on_session_end([])
        self.assertIsNone(p.sync_turn(lab.plan, "收到", session_id=p.session))
        self.assertFalse(lab.posted(p.api))
        detail = activity.snapshot(p.api)["detail"]
        self.assertEqual(detail, dict(ended=2, end_without_sync=1, unmatched=1))
