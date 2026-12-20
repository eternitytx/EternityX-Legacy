"""Historical receipt → minimal topic evidence → Studio. Simulated model replies only."""
import json
from unittest import TestCase

import automation_existing
import brain_loop
import memory_events
import test_brain_cycle as fixture
import test_existing_scope as history


class HistoryFlow(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "capture", "view", "process", "page"):
        locals()[name] = getattr(fixture.BrainCycle, name)

    def reply(self, provider, model, message):
        self.assertNotIn("合成标记", str(message))
        self.assertIn("同句", message["system"])
        return fixture.BrainCycle.reply(self, provider, model, message)

    def test_topics_are_scoped_and_revocable(self):
        self.mode("managed")
        ids = []
        for suffix in ("", "禁止外发。"):
            uid = history.ExistingScope.receipt(self)
            ids.append(uid)
            body = "合成标记 2026-05-01 原文：“销量/报表，质检。”" + suffix
            with self.store.db(True) as db:
                db.execute("UPDATE notes SET body=? WHERE id=?", (body, uid))
                row = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
                db.execute("UPDATE revisions SET record=? WHERE note=?", (json.dumps(dict(row)), uid))
                memory_events._backfill(db, self.who, row, False)
        with self.store.db(True) as db:
            automation_existing.bind(db, self.who, 1, automation_existing.verified(db, self.who))
        self.process()
        before = self.view()["curator"]["history"]
        self.assertEqual((before["total"], before["eligible"], before["planned"]), (2, 1, 0), before)
        for _ in range(3):
            self.assertTrue(brain_loop.batch(self.queue))
        self.assertEqual(self.view()["curator"]["history"]["completed"], 1)
        row = next(i for i in self.page()["items"] if i["id"] == ids[0])
        self.assertEqual((row["history"], row["brain"]["topic"]), ("concepts", "销量"))
        self.queue._brain_seen.clear()
        self.process()
        self.assertFalse(brain_loop.batch(self.queue))
        with self.store.db(True) as db:
            db.execute("DELETE FROM automation_existing")
        self.assertNotIn(ids[0], str(self.page()))
