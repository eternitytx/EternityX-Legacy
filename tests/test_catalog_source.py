"""Isolated local catalog grants with synthetic Studio and native host events."""
import time
from unittest import TestCase

import automation_existing
import catalog_source
import learn_store
import learn_worker
import memory_events
import test_existing_scope as history
import test_managed_learning as fixture
from memory import digest


class CatalogSource(TestCase):
    who = fixture.ManagedLearning.who
    proof = fixture.ManagedLearning.proof
    for name in ("setUp", "key", "mode", "save", "reply"):
        locals()[name] = getattr(fixture.ManagedLearning, name)

    def test_local_receipts(self):
        self.mode("local")
        manual = self.save("手写", "周会安排在周三。", self.admin)
        writer = self.save("接口", "清单按批次整理。")
        delivery = learn_store.Delivery(event_id=digest("sample"), occurred_at=int(time.time()),
            channel="hermes", items=[dict(origin="user", snippet="默认用中文输出周报。")])
        self.assertEqual(learn_store.enqueue(self.queue, self.writer, delivery, self.proof)["accepted"], 1)
        self.assertTrue(learn_worker.batch(self.queue, False))
        old = history.ExistingScope.receipt(self)
        with self.store.db(True) as db:
            def allowed(event):
                changes = db.total_changes
                result = catalog_source.eligible(db, self.who, event)
                self.assertEqual(db.total_changes, changes)
                return result

            studio = memory_events.lookup(db, self.who, manual["id"], 1)
            self.assertTrue(allowed(studio))
            self.assertFalse(catalog_source.eligible(db, ("lab", "b"), studio))
            self.assertFalse(allowed(memory_events.lookup(db, self.who, writer["id"], 1)))
            archived = memory_events._backfill(db, self.who, db.execute(
                "SELECT * FROM notes WHERE id=?", (old,)).fetchone(), False)
            self.assertFalse(allowed(archived))
            automation_existing.bind(db, self.who, 1, automation_existing.verified(db, self.who))
            self.assertTrue(allowed(archived))
            learned = dict(db.execute("SELECT * FROM memory_events WHERE source='learning'").fetchone())
            self.assertTrue(allowed(learned))
            self.assertFalse(allowed(dict(learned, generation=2)))
            self.assertFalse(allowed(dict(learned, source="studio")))
            db.execute("UPDATE learn_events SET status='rejected'")
            self.assertFalse(allowed(learned))
            db.execute("UPDATE learn_events SET status='added'")
            db.execute("UPDATE learn_installations SET paused=1")
            db.execute("UPDATE learn_installations SET paused=0")
            self.assertFalse(allowed(learned))
            db.execute("UPDATE automation_modes SET mode='paused'")
            self.assertFalse(allowed(studio))
        self.call.assert_not_called()
