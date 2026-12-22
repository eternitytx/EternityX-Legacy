"""Recover only enrolled local archives with a matching non-final model attempt."""
import json
import time
import unittest

import agent_models
import draft_review
from memory import stamp
import private_review
import review_journal
from test_agent_pipeline import USAGE
import test_astra_decisions


class ArchivedRetry(unittest.TestCase):
    def setUp(self):
        self.lab = lab = test_astra_decisions.Delegation()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        lab.delegate()
        self.proof = lab.receipt()
        self.uid = self.proof["id"]
        with lab.store.db(True) as db:
            n = dict(db.execute("SELECT * FROM notes WHERE id=?", (self.uid,)).fetchone())
            n.update(status="archived", revision=2, updated=stamp())
            lab.store._write_revision(db, dict(lab.admin, client="Recall 本地终审", id=""), n, None)
            db.execute("INSERT INTO astra_dispositions VALUES(?,?,?,?,?,?,?,?,?)",
                       (*lab.who, "draft", self.uid, 1, "unsupported", "", "", time.time_ns()))
            self.assertEqual(private_review.enroll(db, lab.who, lab.queue, [self.uid]), {self.uid})

    def deliver(self, action, ground):
        lab = self.lab
        lab.call.side_effect = lambda _, m, msg: agent_models.Reply(
            dict(action=action, ground=ground, target="none", **{
                k: v for ref in json.loads(msg["text"])["claims"]
                for k, v in ((ref, "intent" if action == "retry" else "ok"), ("U_"+ref, "U1"))}), USAGE, m.model)
        return draft_review.tick(lab.queue, delivery=(lab.who, self.proof, lab.turns))

    def test_requested_appeal_is_pinned_and_one_shot(self):
        lab = self.lab
        lab.call.side_effect = lambda _, m, msg: agent_models.Reply(
            dict(action="reject", ground="contradicted", target="none", **{
                k: v for ref in json.loads(msg["text"])["claims"]
                for k, v in ((ref, "conflict"), ("U_"+ref, "U1"))}), USAGE, m.model)
        self.assertTrue(draft_review.tick(lab.queue, delivery=(lab.who, self.proof, lab.turns)))
        with lab.store.db(True) as db:
            prior = review_journal.last(db, lab.who, self.uid)
            self.assertEqual(prior["outcome"], "reject")
            self.assertFalse(draft_review.wanted(db, lab.who, lab.queue, [self.uid]))
            request = lambda j: private_review.request_recheck(db, lab.who, lab.queue, self.uid, j)
            self.assertFalse(request("other"))
            self.assertTrue(request(prior["job"]))
            self.assertFalse(request(prior["job"]))
        self.assertTrue(self.deliver("accept", "explicit"))
        self.assertFalse(self.deliver("accept", "explicit"))
        with lab.store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,revision FROM notes").fetchone()), ("active", 4))
            self.assertEqual(db.execute("SELECT count(*) FROM astra_review_log WHERE state='final'").fetchone()[0], 2)

    def test_retry_then_accept_same_original(self):
        lab = self.lab
        self.assertTrue(self.deliver("retry", "uncertain"))
        self.assertFalse(self.deliver("accept", "explicit"))  # Backoff still applies.
        with lab.store.db(True) as db:
            held = review_journal.last(db, lab.who, self.uid)
            self.assertEqual((held["state"], held["outcome"]), ("retry", "retry"))
            self.assertTrue(held["model"])
            db.execute("UPDATE astra_review_log SET ready=0 WHERE job=?", (held["job"],))
            self.assertEqual(draft_review.wanted(db, lab.who, lab.queue, [self.uid]), [self.uid])
        self.assertTrue(self.deliver("accept", "explicit"))
        self.assertFalse(self.deliver("accept", "explicit"))
        self.assertEqual(lab.call.call_count, 2)
        with lab.store.db() as db:
            self.assertEqual([tuple(n) for n in db.execute("SELECT id,status,revision FROM notes")],
                             [(self.uid, "active", 3)])
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT state,attempt FROM astra_review_log ORDER BY rowid")],
                [("waiting", 0), ("retry", 1), ("final", 2)])
            self.assertEqual(db.execute("SELECT model FROM draft_results WHERE job=?",
                                        (held["job"],)).fetchone()[0], held["model"])

    def test_unmatched_or_terminal_receipt_cannot_reopen(self):
        lab = self.lab
        self.assertTrue(self.deliver("retry", "uncertain"))
        with lab.store.db(True) as db:
            db.execute("UPDATE astra_review_log SET ready=0 WHERE state='retry'")
            for tamper in ("UPDATE draft_checks SET model='different'",
                           "UPDATE draft_results SET state='declined'",
                           "UPDATE draft_results SET job='unrelated'",
                           "UPDATE astra_review_log SET owner='other' WHERE state='retry'",
                           "UPDATE agent_dispatch SET returned_model=NULL"):
                with self.subTest(change=tamper):
                    db.execute("SAVEPOINT mismatch")
                    try:
                        db.execute(tamper)
                        self.assertFalse(private_review._original(db, lab.who, self.uid))
                    finally:
                        db.execute("ROLLBACK TO mismatch")
                        db.execute("RELEASE mismatch")
        self.assertEqual(lab.call.call_count, 1)
