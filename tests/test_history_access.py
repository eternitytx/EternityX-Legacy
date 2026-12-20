"""Synthetic original receipts in an isolated Store, no inference."""
import json
from unittest import TestCase

import automation_existing
import history_access
import memory_events
import test_existing_scope as history
import test_managed_learning as fixture


class HistoryAccess(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    for name in ("setUp", "key", "mode", "reply", "save"):
        locals()[name] = getattr(fixture.ManagedLearning, name)

    def test_receipt_and_live_vetoes(self):
        self.mode("local")
        uid = history.ExistingScope.receipt(self)
        with self.store.db(True) as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
            event = memory_events._backfill(db, self.who, row, False)
            ref = (*self.who, uid, 1)
            db.execute("INSERT INTO catalog_entries VALUES(?,?,?,?,?,1,'','','',0)", (*ref, event["id"]))

            def load(item=event, hints=None):
                before = db.total_changes
                result = history_access.load(db, self.who, item, hints or {})
                self.assertEqual(db.total_changes, before)
                return result

            self.assertEqual(load(), (None, "scope"))
            automation_existing.bind(db, self.who, 1, automation_existing.verified(db, self.who))
            note, reason = load()
            self.assertEqual(reason, "")
            self.assertEqual(note["body"], row["body"])
            self.assertEqual(note["event"], event)
            self.assertIsNone(note["record"])
            for change in (dict(owner="b"), dict(revision=2), dict(id="fake"), dict(source="studio")):
                self.assertEqual(load(dict(event, **change)), (None, "scope"))
            self.assertEqual(load(hints={uid: 0}), (None, "excluded"))
            db.execute("INSERT INTO catalog_exclusions VALUES(?,?,?,?)", ref)
            self.assertEqual(load(), (None, "excluded"))
            db.execute("DELETE FROM catalog_exclusions")
            db.execute("UPDATE catalog_entries SET bucket='review'")
            self.assertEqual(load(), (None, "review"))
            db.execute("UPDATE catalog_entries SET bucket=''")
            db.execute("INSERT INTO project_records VALUES(?,1,?)", (uid, json.dumps(dict(topic="河湾"))))
            self.assertEqual(load(), (None, "project"))
            db.execute("DELETE FROM project_records")
            db.execute("""INSERT INTO managed_tasks(job,project,owner,generation,task,provider,route,
                trigger,fingerprint,binding,state,reason,created,updated)
                VALUES('j',?,?,1,'pair','local','duplicate','test','fp','','pending','','','')""", self.who)
            db.execute("INSERT INTO managed_refs VALUES('j',1,?,?,1,0,1)", (event["id"], uid))
            self.assertEqual(load(), (None, "conflict"))
            db.execute("UPDATE notes SET body='changed' WHERE id=?", (uid,))
            self.assertEqual(load(), (None, "scope"))
        self.call.assert_not_called()
