"""Readback before publishing a vote. Synthetic drafts only."""
import unittest

import private_review_apply as apply
import review_verify
import test_private_review_apply
import test_partial_apply


class Readback(unittest.TestCase):
    def test_merge_and_rollback(self):
        lab = test_private_review_apply.ApplyVote()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        old = lab.create("蓝杉计划采用双栏排版。", actor=lab.studio, status="active")
        note = lab.create("左栏显示摘要，右栏保留图表。")
        vote = dict(action="merge", target=(old["id"], 1))
        with lab.store.db(True) as db:
            db.execute("SAVEPOINT verify")
            try:
                result = apply.apply(db, lab.store, lab.who, note, "merge", old["id"], 1)
                review_verify.verify(db, lab.who, note, vote, result, "merge")
                db.execute("UPDATE notes SET body='错误' WHERE id=?", (old["id"],))
                with self.assertRaises(ValueError):
                    review_verify.verify(db, lab.who, note, vote, result, "merge")
            finally:
                db.execute("ROLLBACK TO verify")
                db.execute("RELEASE verify")
        self.assertEqual(lab.head(old["id"]), old)
        self.assertEqual(lab.head(note["id"]), note)

    def test_partial(self):
        lab = test_partial_apply.PartialApply()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        vote = dict(action="accept", target=("", 0), supported={"C1":"U1"}, body=lab.first,
                    gaps={"C2":"scope:U1", "C3":"absent:U0"})
        with lab.store.db(True) as db:
            note = lab.head(db)
            result = apply.apply_partial(db, lab.store, lab.who, note, lab.first, supported=vote["supported"])
            review_verify.verify(db, lab.who, note, vote, result, "partial")
            with self.assertRaises(ValueError):
                review_verify.verify(db, lab.who, note, vote, dict(result, revision=1), "partial")
            with self.assertRaises(ValueError):
                review_verify.verify(db, lab.who, note, dict(vote, body=note["body"]), result, "partial")
