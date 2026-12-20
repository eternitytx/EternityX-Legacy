"""Synthetic storage tests, independent of the agent and any live provider."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import memory_events as events
from memory import Store
from test_store import Stub


WHO = ("lab", "a")
OTHER = ("lab", "b")


class EventTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / "live", Stub())
        self.writer = self.key("Hermes")
        self.studio = self.key("Studio", access="studio")
        self.other = self.key("Other", user="b")
        self.payload = dict(title="青枫试运行", body="青枫项目先在甲机试运行。", kind="decision")

    def key(self, label, *, user="a", access="write"):
        return self.store.auth(self.store.issue(user, "lab", label, access, True))

    def save(self, actor=None, **data):
        return self.store.save(actor or self.studio, {**self.payload, **data})

    def test_atomic_index_event_and_replay(self):
        with self.store.db() as db:
            db.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON memory_events
                          BEGIN SELECT RAISE(ABORT, 'test'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(self.writer, kind="fact")
        with self.store.db() as db:
            for table in ("notes", "revisions", "keywords", "indexdb.vectors", "memory_events"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            db.execute("DROP TRIGGER fail_event")
        with patch.object(self.store.encoder, "encode", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.save(self.writer, kind="fact")
        first = self.save(self.writer, kind="fact", event_id="synthetic-callback")
        self.assertEqual(self.save(self.writer, kind="fact", event_id="synthetic-callback"), first)
        self.assertEqual(self.store.read(self.writer, first["id"])["body"], first["body"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_events").fetchone()[0], 1)
            event = events.lookup(db, WHO, first["id"], 1)
            self.assertEqual((event["source"], event["client"]), ("writer", self.writer["id"]))
            self.assertNotIn("synthetic-callback", json.dumps(event))
            self.assertNotIn(first["body"], json.dumps(event, ensure_ascii=False))
            self.assertEqual(events.read(db, WHO, event)["body"], first["body"])
            self.assertIsNone(events.lookup(db, OTHER, first["id"], 1))
            self.assertIsNone(events.read(db, OTHER, event))
            self.assertIsNone(events.read(db, WHO, dict(event, client=self.other["id"])))

    def test_learning_actor_and_revision_invalidation(self):
        actor = dict(self.studio, learning_client=self.writer["id"], learning_event="e" * 32,
                     learning_occurred=12345, learning_received=12346)
        uid = self.save(actor)["id"]
        second = self.save(id=uid, revision=1, body="改在乙机试运行，甲机方案作废。")
        with self.assertRaisesRegex(ValueError, "已有更新"):
            self.save(id=uid, revision=1, body="并发旧版本")
        self.save(id=uid, revision=2, status="archived")
        self.save(id=uid, revision=3)
        with self.store.db() as db:
            first, second_ref, third, fourth = [events.lookup(db, WHO, uid, r) for r in range(1, 5)]
            self.assertEqual(first["source"], "learning")
            self.assertEqual(first["client"], self.writer["id"])
            self.assertEqual(first["source_event"], "e" * 32)
            self.assertEqual((first["occurred"], first["received"]), (12345, 12346))
            self.assertEqual(first["previous_revision"], 0)
            self.assertEqual(second_ref["source"], "studio")
            self.assertEqual(second_ref["revision"], second["revision"])
            self.assertEqual([e["action"] for e in (first, second_ref, third, fourth)],
                             ["create", "edit", "archive", "restore"])
            self.assertTrue(events.current(db, WHO, fourth))
            self.assertFalse(any(events.current(db, WHO, e) for e in (first, second_ref, third)))
            db.execute("DELETE FROM members WHERE project=? AND user=?", WHO)
            self.assertIsNone(events.lookup(db, WHO, uid, 4))
            self.assertFalse(events.current(db, WHO, fourth))

    def test_no_secret_and_no_spoofed_origin(self):
        with self.assertRaises(ValueError):
            self.save(body="api_key=" + "fake12345" * 5)
        with self.assertRaises(ValueError):
            self.save(dict(self.studio, learning_event="not-an-id"))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM memory_events").fetchone()[0], 0)

    def test_restart_backfill_overlap_and_due_without_new_input(self):
        old = self.save(self.writer, title="周报语言", kind="preference", body="默认用中文输出周报。")
        self.save(title="旧待审", status="draft")
        self.save(title="旧停用", status="archived")
        self.save(title="允许共享", scope="shared")
        self.save(self.other, title="另一人", kind="fact")
        with self.store.db(True) as db:
            # Simulate 1.5.1: current revisions exist but no change log or source IDs.
            db.execute("DELETE FROM memory_events WHERE project=? AND owner=?", WHO)
            self.assertEqual(events.prepare(db, WHO, 1, limit=1, now=10)["scanned"], 1)
        self.store = Store(self.root / "live", Stub())
        live = self.save(self.writer, kind="experience", title="不归项目", body="验收后保留记录。")
        with self.store.db(True) as db:
            while not events.prepare(db, WHO, 1, limit=1, now=11)["history_done"]:
                self.assertLess(events.stats(db, WHO)["scanned"], 6)
            events.prepare(db, WHO, 1, now=11)
            claimed = events.claim(db, WHO, 1, now=11)
            by_note = {row["note"]: row for row in claimed}
            self.assertEqual(len(claimed), 2)
            self.assertEqual(set(by_note), {old["id"], live["id"]})
            self.assertEqual(by_note[old["id"]]["trigger"], "historical")
            self.assertEqual(by_note[old["id"]]["client"], "")
            self.assertFalse(events.source_live(db, WHO, by_note[old["id"]]))
            self.assertTrue(events.source_live(db, WHO, by_note[live["id"]]))
            self.assertEqual(by_note[live["id"]]["trigger"], "incremental")
            self.assertFalse(events.claim(db, OTHER, 1, now=11))
            self.assertEqual(events.stats(db, WHO)["ignored"], 3)
            for row in claimed:
                self.assertTrue(events.finish(db, WHO, row, "done", due=20))
                self.assertFalse(events.replay(db, WHO, row["id"], 1))
            changes_before = db.total_changes
            self.assertFalse(events.has_work(db, WHO, 1, now=19))
            self.assertTrue(events.has_work(db, WHO, 1, now=20))
            self.assertEqual(db.total_changes, changes_before)
            self.assertEqual(events.prepare(db, WHO, 1, now=19)["queued"], 0)
            self.assertFalse(events.claim(db, WHO, 1, now=19))
            self.assertEqual(events.prepare(db, WHO, 1, now=20)["review"], 2)
            self.assertEqual([e["trigger"] for e in events.claim(db, WHO, 1, now=20)],
                             ["review", "review"])
            self.assertEqual(events.stats(db, WHO)["replays"], 2)
            self.assertEqual(len(events.changes(db, WHO)), 5)
            self.assertEqual(len(events.changes(db, OTHER)), 1)

    def test_late_attempt_replay_ambiguous_failure_and_policy_change(self):
        self.save()
        with self.store.db(True) as db:
            events.prepare(db, WHO, 1)
            first, = events.claim(db, WHO, 1)
            self.assertEqual(events.recover(db), 1)
            second, = events.claim(db, WHO, 1)
            self.assertFalse(events.finish(db, WHO, first, "done"))
            with self.assertRaises(ValueError):
                events.finish(db, WHO, second, "failed", reason="some_private_value")
            self.assertTrue(events.finish(db, WHO, second, "failed", reason="local_error"))
            self.assertTrue(events.replay(db, WHO, first["id"], 1))
            self.assertFalse(events.replay(db, WHO, first["id"], 1))
            third, = events.claim(db, WHO, 1)
            self.assertTrue(events.finish(db, WHO, third, "unknown"))
            self.assertFalse(events.replay(db, WHO, first["id"], 1))
            self.assertFalse(events.recover(db))
            events.prepare(db, WHO, 1)
            self.assertFalse(events.claim(db, WHO, 1))
            events.prepare(db, WHO, 2)
            task, = events.claim(db, WHO, 2)
            self.assertEqual(events.cancel(db, WHO), 1)
            self.assertFalse(events.finish(db, WHO, task, "done"))
            self.assertFalse(events.has_work(db, WHO, 2))
            self.assertFalse(events.prepare(db, WHO, 1)["queued"])
            self.assertFalse(events.prepare(db, WHO, 2)["queued"])
            self.assertEqual(events.stats(db, WHO)["cancelled"], 1)

    def test_superseded_job_and_client_revocation(self):
        uid = self.save(self.writer, kind="fact")["id"]
        with self.store.db(True) as db:
            events.prepare(db, WHO, 1)
            original, = events.claim(db, WHO, 1)
            self.assertTrue(events.source_live(db, WHO, original))
            db.execute("DELETE FROM clients WHERE id=?", (self.writer["id"],))
            self.assertFalse(events.source_live(db, WHO, original))
            self.assertTrue(events.current(db, WHO, original))
        self.save(id=uid, revision=1, body="纠正为乙机。")
        with self.store.db(True) as db:
            self.assertFalse(events.finish(db, WHO, original, "done"))
            self.assertEqual(events.stats(db, WHO)["stale"], 1)
            events.prepare(db, WHO, 1)
            latest, = events.claim(db, WHO, 1)
            self.assertEqual((latest["revision"], latest["source"]), (2, "studio"))
            self.assertFalse(events.source_live(db, WHO, latest))
            self.assertEqual([e["note"] for e in events.changes(db, WHO, original["seq"])], [uid])
            db.execute("DELETE FROM members WHERE project=? AND user=?", WHO)
            self.assertFalse(events.changes(db, WHO))
            self.assertFalse(events.claim(db, WHO, 1))
            self.assertFalse(events.stats(db, WHO)["events"])

    def test_history_requires_exact_receipt_and_live_grant(self):
        import learn_store

        uid = self.save()["id"]
        client = self.writer["id"]
        with self.store.db() as db:
            db.executescript(learn_store.SCHEMA)
        with self.store.db(True) as db:
            db.execute("DELETE FROM memory_events WHERE note=?", (uid,))
            db.execute("INSERT INTO learn_settings(project,owner,enabled) VALUES(?,?,1)", WHO)
            db.execute("INSERT INTO learn_clients VALUES(?,?,?,'hermes','lab-machine',1,2,'')",
                       (client, *WHO))
            db.execute("""INSERT INTO learn_events(id,project,owner,client,label,channel,device,event,
                          part,origin,occurred,received,created,updated,status,note,revision)
                          VALUES(?,?,?,?,'Hermes','hermes','lab-machine',?,0,'user',3,4,'','','added',?,1)""",
                       ("a" * 32, *WHO, client, "b" * 64, uid))
            db.execute("INSERT INTO learn_history VALUES(?,?,?,'','add',?,0,1)", (*WHO, "a" * 32, uid))
            events.prepare(db, WHO, 1)
            row, = events.claim(db, WHO, 1)
            self.assertEqual((row["source"], row["trigger"], row["occurred"]),
                             ("learning", "historical", 3))
            self.assertTrue(events.source_live(db, WHO, row))
            db.execute("UPDATE learn_clients SET enabled=0")
            self.assertFalse(events.source_live(db, WHO, row))
