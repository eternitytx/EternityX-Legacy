"""Deterministic pairing changes sharing the exact same wall-clock second."""
from pathlib import Path
import tempfile
import unittest
import uuid

import learn_store
import memory_events as events
import snapshots
from memory import Store
from test_store import Stub


WHO = ("lab", "a")


class Fence(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / "db", Stub())
        self.a, self.b = [self.store.auth(self.store.issue("a", "lab", name, "write", True))
                          for name in ("one", "two")]
        with self.store.db() as db:
            db.executescript(learn_store.SCHEMA + events.LEARNING_SCHEMA)
            db.execute("INSERT INTO learn_settings(project,owner,enabled,since) VALUES(?,?,1,10)", WHO)
            for actor in (self.a, self.b):
                db.execute("INSERT INTO learn_clients VALUES(?,?,?,'hermes','fixture',1,10,'')",
                           (actor["id"], *WHO))
                db.execute("INSERT INTO learn_installations VALUES(?,?,?,'proof','',0)",
                           (actor["id"], *WHO))

    def learn(self, actor):
        key = uuid.uuid4().hex
        with self.store.db(True) as db:
            db.execute("""INSERT INTO learn_events(id,project,owner,client,label,channel,device,event,
                          part,origin,occurred,received,created,updated,status)
                          VALUES(?,?,?,?,'fixture','hermes','fixture',?,0,'user',10,10,'','','added')""",
                       (key, *WHO, actor["id"], key * 2))
            row = db.execute("SELECT * FROM learn_events WHERE id=?", (key,)).fetchone()
            n = self.store.save(learn_store.as_actor(row), dict(title="合成周报", body="采用中文。"),
                                transaction=db)
            db.execute("UPDATE learn_events SET note=?,revision=1 WHERE id=?", (n["id"], key))
            db.execute("INSERT INTO learn_history VALUES(?,?,?,'','add',?,0,1)", (*WHO, key, n["id"]))
            return events.lookup(db, WHO, n["id"], 1)

    def test_same_second_old_queued_other_pair_and_manual_write(self):
        old, other = self.learn(self.a), self.learn(self.b)
        manual = self.store.save(self.a, dict(title="合成月报", body="月底归档。"))
        with self.store.db(True) as db:
            events.prepare(db, WHO, 1)
            self.assertTrue(events.source_live(db, WHO, old))
            for paused in (1, 0):
                db.execute("UPDATE learn_installations SET paused=? WHERE client=?", (paused, self.a["id"]))
        new = self.learn(self.a)
        with self.store.db(True) as db:
            self.assertFalse(events.source_live(db, WHO, dict(old, seq=new["seq"] + 1)))
            self.assertIsNone(events.read(db, WHO, old))
            for item in (other, new, events.lookup(db, WHO, manual["id"], 1)):
                self.assertTrue(events.source_live(db, WHO, item))
            events.prepare(db, WHO, 1)
            self.assertEqual({e["note"] for e in events.claim(db, WHO, 1)},
                             {new["note"], other["note"], manual["id"]})
        self.assertEqual(self.store.read(self.a, old["note"])["body"], "采用中文。")
        info = snapshots.backup(self.store, self.root / "backup")
        self.assertEqual(info["counts"]["memory_learning_fence"], 0)
        transfer = self.root / "transfer.json"
        snapshots.export_json(self.store, transfer)
        self.assertNotIn("memory_learning_fence", transfer.read_text())

    def test_rotation_unpair_rebind_and_owner_disable(self):
        peer = self.learn(self.b)
        for table, field, temporary, restored in (
            ("learn_installations", "verifier", "changed", "proof"),
            ("learn_clients", "enabled", 0, 1),
            ("learn_clients", "device", "other", "fixture"),
            ("learn_clients", "channel", "codex", "hermes"),
        ):
            item = self.learn(self.a)
            with self.store.db(True) as db:
                self.assertTrue(events.source_live(db, WHO, item))
                for value in (temporary, restored):
                    db.execute(f"UPDATE {table} SET {field}=? WHERE client=?", (value, self.a["id"]))
                self.assertFalse(events.source_live(db, WHO, item))
                self.assertTrue(events.source_live(db, WHO, peer))
        item = self.learn(self.a)
        with self.store.db(True) as db:
            db.execute("DELETE FROM learn_installations WHERE client=?", (self.a["id"],))
            self.assertFalse(events.source_live(db, WHO, item))
            self.assertTrue(events.source_live(db, WHO, peer))
            db.execute("UPDATE learn_settings SET enabled=0")
            db.execute("UPDATE learn_settings SET enabled=1")
            self.assertFalse(events.source_live(db, WHO, peer))
