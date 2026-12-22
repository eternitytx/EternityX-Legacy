"""Synthetic writer events, real SQLite revisions, indexes and delegation."""
import json
import unittest

import private_review_apply as votes
import review_journal as journal
import test_astra_decisions


class PartialApply(unittest.TestCase):
    first = "蓝杉计划默认使用双栏布局。"
    second = "左栏显示图表。"
    last = "右栏显示摘要。"

    def setUp(self):
        self.lab = lab = test_astra_decisions.Delegation()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        lab.delegate()
        self.store, self.who = lab.store, lab.who
        self.item = dict(title="图表和摘要", body=self.first+self.second+self.last,
                         status="draft", kind="decision", event_id="partial-one", session="local")
        self.uid = self.store.save(lab.writer, self.item)["id"]

    def head(self, db):
        return dict(db.execute("SELECT * FROM notes WHERE id=?", (self.uid,)).fetchone())

    def test_replay_then_extend(self):
        with self.store.db(True) as db:
            original = self.head(db)
            journal.start(db, self.who, self.uid, 1, "first")
            result = votes.apply_partial(db, self.store, self.who, original, self.first, supported=["C1"])
            self.assertTrue(journal.finish(db, "first", "partial", result=result, model="synthetic", ground="explicit"))
            active = self.head(db)
            self.assertEqual((active["status"], active["scope"], active["revision"]), ("active", "private", 2))
            self.assertNotIn("摘要", active["title"]+active["body"])
            self.assertEqual(json.loads(db.execute("SELECT record FROM revisions WHERE revision=1").fetchone()[0]),
                             original)
        replay = self.store.save(self.lab.writer, self.item)
        self.assertEqual((replay["id"], replay["revision"], replay["body"]), (self.uid, 2, self.first))
        with self.assertRaises(ValueError):
            self.store.save(self.lab.writer, dict(self.item, body="另一项需求。"))
        with self.store.db(True) as db:
            journal.start(db, self.who, self.uid, 2, "second")
            body = self.first+"\n"+self.last
            for previous, text in [(None, body), ("旧修订", body), (self.first, self.last)]:
                with self.assertRaises(votes.Conflict):
                    votes.apply_partial(db, self.store, self.who, active, text, previous_body=previous,
                                        supported=["C3"] if text == self.last else ["C1", "C3"])
            result = votes.apply_partial(db, self.store, self.who, active, body,
                                         previous_body=self.first, supported=["C1", "C3"])
            self.assertEqual(result["revision"], 3)
            self.assertTrue(journal.finish(db, "second", "partial", result=result, model="synthetic", ground="explicit"))
            current = self.head(db)
            self.assertEqual(current["body"], body)
            self.assertEqual(votes.apply_partial(db, self.store, self.who, current, body,
                                                 previous_body=body, supported=["C1", "C3"])["revision"], 3)
            db.execute("UPDATE astra_review_log SET grant_hash='stale'")
            with self.assertRaises(votes.Conflict):
                votes.apply_partial(db, self.store, self.who, current, original["body"], previous_body=body,
                                    supported=["C1", "C2", "C3"])
            self.assertEqual([tuple(r) for r in db.execute("SELECT id,rev FROM indexdb.vectors")], [(self.uid, 3)])
            self.assertEqual([r[0] for r in db.execute("SELECT action FROM memory_events ORDER BY revision")],
                             ["create", "confirm", "merge"])

    def test_full_recovery(self):
        with self.store.db(True) as db:
            journal.start(db, self.who, self.uid, 1, "first")
            result = votes.apply_partial(db, self.store, self.who, self.head(db), self.first, supported=["C1"])
            journal.finish(db, "first", "partial", result=result, model="synthetic", ground="explicit")
            journal.start(db, self.who, self.uid, 2, "second")
            result = votes.apply_partial(db, self.store, self.who, self.head(db), self.item["body"],
                                         previous_body=self.first, supported=["C1", "C2", "C3"])
            journal.finish(db, "second", "accept", result=result, model="synthetic", ground="explicit")
        replay = self.store.save(self.lab.writer, self.item)
        self.assertEqual((replay["id"], replay["revision"], replay["body"]), (self.uid, 3, self.item["body"]))

    def test_conflicts_preserve_draft(self):
        self.lab.save("已有布局", self.first, status="active")
        with self.store.db(True) as db:
            row = self.head(db)
            for body in [self.first, "没有在原文出现的句子。", ""]:
                with self.assertRaises(votes.Conflict):
                    votes.apply_partial(db, self.store, self.who, row, body, supported=["C1"])
            self.assertEqual(self.head(db), row)
