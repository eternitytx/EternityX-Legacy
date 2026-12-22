"""Only intact and individually authorized summaries may enter a merged comparison."""
import json
import time
import unittest

import agent_models
import draft_review
from memory import stamp
import private_review
import review_journal
import test_astra_decisions
from test_agent_pipeline import USAGE
from test_private_review import with_plan


class MergedHistory(unittest.TestCase):
    def setUp(self):
        lab = self.lab = test_astra_decisions.Delegation()
        self.addCleanup(lab.doCleanups)
        lab.setUp()

    def legacy(self):
        lab = self.lab
        p = lab.receipt("base")
        with lab.store.db(True) as db:
            draft_review.configure(db, lab.who, lab.queue, True)
        self.assertTrue(draft_review.tick(lab.queue, delivery=(lab.who, p, lab.turns)))
        with lab.store.db() as db:
            self.assertIsNone(review_journal.last(db, lab.who, p["id"]))
            self.assertEqual(db.execute("SELECT state FROM draft_checks").fetchone()[0], "approved")
        lab.delegate()
        return p

    def vote(self, p, action, ground, ref="R1"):
        lab = self.lab

        @with_plan
        def answer(_, model, msg):
            self.history = json.loads(msg["text"])["history"]
            return agent_models.Reply(dict(action=action, ground=ground, target=ref, **{
                k: v for code in json.loads(msg["text"])["claims"]
                for k, v in ((code, "ok"), ("U_"+code, "U1"))}), USAGE, model.model)

        lab.call.side_effect = answer
        self.assertTrue(draft_review.tick(lab.queue, delivery=(lab.who, p, lab.turns)))
        with lab.store.db() as db:
            self.assertEqual(review_journal.status(db, lab.who, p["id"])["outcome"], action)

    def test_legacy_approval_two_appends_then_duplicate(self):
        lab = self.lab
        root = self.legacy()["id"]
        extra = lab.receipt("second", body="品牌列表按拼音排序。")
        with lab.store.db(True) as db:
            n = dict(db.execute("SELECT * FROM notes WHERE id=?", (extra["id"],)).fetchone())
            n.update(status="archived", revision=2, updated=stamp())
            lab.store._write_revision(db, dict(lab.admin, client="Recall 本地终审", id=""), n, None)
            db.execute("INSERT INTO astra_dispositions VALUES(?,?,?,?,?,?,?,?,?)",
                       (*lab.who, "draft", extra["id"], 1, "restricted", "", "", time.time_ns()))
            self.assertEqual(private_review.enroll(db, lab.who, lab.queue, [extra["id"]]), {extra["id"]})
        self.vote(extra, "supplement", "extension")
        self.vote(lab.receipt("third", body="允许同时选择多个品牌。"), "merge", "extension")
        duplicate = lab.receipt("fourth", body="品牌列表按拼音排序。")
        self.vote(duplicate, "duplicate", "equivalent")
        with lab.store.db() as db:
            active = db.execute("SELECT id,revision,body FROM notes WHERE status='active'").fetchall()
            self.assertEqual([(r["id"], r["revision"]) for r in active], [(root, 4)])
            self.assertEqual([x["text"] for x in self.history], [active[0]["body"]])
            self.assertEqual(review_journal.status(db, lab.who, duplicate["id"])["related_id"], root)
            self.assertNotIn(root, str(self.history))
            self.assertNotIn(extra["id"], str(self.history))

    def test_older_daily_summary_needs_original_independent_grant(self):
        import daily_sources
        import instant_links
        import managed_evidence

        lab = self.lab
        with lab.store.db(True) as db:
            instant_links.enable(db, lab.who, lab.queue)
        base = self.legacy()
        uid = base["id"]
        old = {k: v for k, v in base.items() if k not in ("context_hash", "evidence")}
        old["matched"] = [[0, 6]]
        with lab.store.db(True) as db:
            db.execute("UPDATE draft_checks SET proof=? WHERE note=?", (json.dumps(old), uid))
            source = daily_sources.source(db, lab.who, lab.queue, uid, 2, managed_evidence.weights(db, lab.who))
            summary, = daily_sources.prepare(source, "redacted", 1)["paragraphs"]
        extra = lab.receipt("supplement", body="同时支持多选。")
        self.vote(extra, "supplement", "extension")
        self.assertEqual(self.history[0]["text"], summary)
        p = lab.receipt("repeat", body="同时支持多选。")
        with lab.store.db(True) as db:
            n = dict(db.execute("SELECT * FROM notes WHERE id=?", (p["id"],)).fetchone())
            wanted = db.execute("SELECT body FROM notes WHERE id=?", (extra["id"],)).fetchone()[0]
            history, _ = private_review.related(db, lab.who, lab.queue, n, p)
            self.assertEqual([item["text"] for item in history], [summary + "\n" + wanted])
            self.assertNotIn("matched", str(history))
            # A later subscription must not grant access to an older base note.
            db.execute("UPDATE instant_link_access SET after_seq=(SELECT seq FROM memory_events "
                       "WHERE note=? AND revision=2)", (uid,))
            self.assertEqual(private_review.related(db, lab.who, lab.queue, n, p), ([], {}))

    def test_one_unverified_member_suppresses_whole_history(self):
        lab = self.lab
        lab.delegate()
        base = lab.receipt("first")
        self.vote(base, "accept", "explicit", "none")
        extra = lab.receipt("second", body="默认选择最近用过的品牌。")
        self.vote(extra, "supplement", "extension")
        p = lab.receipt("third", body="允许同时选择多个品牌。")
        with lab.store.db(True) as db:
            def read():
                n = dict(db.execute("SELECT * FROM notes WHERE id=?", (p["id"],)).fetchone())
                return private_review.related(db, lab.who, lab.queue, n, p)

            self.assertEqual(len(read()[0]), 1)
            for sql, values in (
                ("INSERT INTO agent_private VALUES(?,?,?)", (*lab.who, extra["id"])),
                ("UPDATE learn_clients SET enabled=0", ()),
                ("UPDATE agent_dispatch SET returned_model=NULL WHERE job=(SELECT job FROM draft_checks WHERE note=?)",
                 (base["id"],)),
                ("UPDATE draft_checks SET proof=json_set(proof,'$.workspace',?) WHERE note=?",
                 ("b" * 16, extra["id"])),
                ("UPDATE astra_review_log SET owner='other' WHERE lane='draft' AND target=?", (extra["id"],)),
                ("UPDATE memory_events SET batch='' WHERE action='merge'", ()),
                ("UPDATE memory_events SET source='studio',action='edit',client=? WHERE action='merge'",
                 (lab.writer["id"],)),
                ("DELETE FROM astra_review_log WHERE lane='draft' AND target=?", (base["id"],)),
                ("DELETE FROM draft_checks WHERE note=?", (extra["id"],)),
                ("UPDATE revisions SET record=json_set(record,'$.body','edited') WHERE revision=2 AND note=?",
                 (base["id"],)),
            ):
                with self.subTest(sql=sql):
                    db.execute("SAVEPOINT edit")
                    try:
                        self.assertEqual(db.execute(sql, values).rowcount, 1)
                        self.assertEqual(read(), ([], {}))
                    finally:
                        db.execute("ROLLBACK TO edit")
                        db.execute("RELEASE edit")
