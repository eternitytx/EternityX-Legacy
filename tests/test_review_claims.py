"""Synthetic, scoped claim selection. No model or external service."""
import json
import unittest

import private_review
import test_private_review


class Claims(unittest.TestCase):
    def test_reject_requires_bound_pointers(self):
        message = private_review.review_message(dict(requirement="需求已提出。以后全部默认开启。",
                user_context=[dict(user="建议考虑这个功能")]), {"R1": ("fixture", 1)})
        content = json.loads(message["text"])
        self.assertEqual(content["claims"]["C2"], "以后全部默认开启。")
        self.assertEqual(content["user_context"][0]["ref"], "U1")
        for key, clause in [("explicit","C1"),("uncertain","C1"),("unsupported","none"),("scope:U2","C1"),("scope:U1","C3"),
                            ("scope:U1","R1"),("absent:U1","C1"),("scope:U1","none"),
                            ("scope:U1 + injected text","C2")]:
            vote = dict(action="reject", ground=key, target=clause)
            self.assertIsNone(private_review.validated_vote(vote, {"R1": ("fixture", 1)}, message))
        self.assertTrue(private_review.validated_vote(
            dict(action="accept", ground="explicit", target="none"), {}, message))

    def test_interrupted_dispatch_keeps_original_and_reservation(self):
        from unittest.mock import patch
        import review_journal
        harness = test_private_review.Review()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        p = harness.lab.receipt()
        with patch.object(private_review, "dispatch", side_effect=RuntimeError):
            self.assertTrue(harness.deliver(p))
        with harness.store.db() as db:
            j = review_journal.last(db, harness.who, p["id"])
            self.assertEqual(j["state"], "reconcile")
            self.assertEqual(db.execute("SELECT status FROM agent_ledger WHERE job=?", (j["job"],)).fetchone()[0],
                             "interrupted")
            self.assertEqual(db.execute("SELECT status FROM notes WHERE id=?", (p["id"],)).fetchone()[0], "draft")
        self.assertFalse(harness.deliver(p))

    def test_invalid_then_bound_rejection(self):
        harness = test_private_review.Review()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        p = harness.lab.receipt(body="周报按项目分类。所有项目不再复核。")
        harness.vote("reject", "unsupported")
        self.assertTrue(harness.deliver(p))
        self.assertTrue(harness.status(p)["retryable"])
        harness.allow_retry()
        harness.vote("reject", "exception:U1", "C4")
        self.assertTrue(harness.deliver(p))
        receipt = harness.status(p)
        self.assertEqual(receipt["state"], "archived")
        for part in ("所有项目不再复核", "原话第1条", "未取消既有例外"):
            self.assertIn(part, receipt["reason"])
        with harness.store.db() as db:
            for table in ("astra_review_log","draft_results"):
                self.assertNotIn("所有项目不再复核", str(list(map(tuple, db.execute("SELECT reason FROM "+table)))))
