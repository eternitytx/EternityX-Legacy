"""Offline tests using paired, synthetic local accounts and a disabled provider."""
from contextlib import closing
import hashlib
import json
import sqlite3
from unittest import TestCase

import automation_policy as policy
import managed_learning
import memory_events as events
import snapshots
import test_existing_scope as fixture
from memory import Store
from test_store import Stub


class StorageV2(TestCase):
    who = fixture.ExistingScope.who
    setUp = fixture.ExistingScope.setUp
    receipt = fixture.ExistingScope.receipt
    cmd = fixture.ExistingScope.cmd
    switch = fixture.ExistingScope.switch

    def authorize(self):
        uid = self.receipt()
        self.switch("managed", providers=["flash"], existing=True)
        self.assertTrue(managed_learning.batch(self.queue, False))
        with self.store.db(True) as db:
            item = events.lookup(db, self.who, uid, 1)
            self.assertTrue(policy.cloud_allowed(db, self.who, self.queue, "flash", [item]))
            db.execute("INSERT INTO learn_context_refs VALUES(?, '', ?, 1, 15)", (self.codex["id"], uid))
        return uid, item

    def test_both_formats_reopen_without_authority(self):
        uid, event = self.authorize()
        snapshot, transfer = self.root / "copy", self.root / "transfer.json"
        snapshots.backup(self.store, snapshot)
        info = snapshots.export_json(self.store, transfer)
        for kind in ("sqlite", "json"):
            dest = self.root / kind
            if kind == "sqlite":
                snapshots.restore(snapshot, dest, Stub())
            else:
                snapshots.restore_json(transfer, dest, Stub(), sha256=info["sha256"])
            reopened = Store(dest, Stub())
            with self.assertRaises(PermissionError):
                reopened.auth(self.writer_key)
            owner = reopened.auth(reopened.issue("a", "lab", "new", "studio", True, register=False))
            peer = reopened.auth(reopened.issue("b", "lab", "new", "studio", True, register=False))
            with self.assertRaises(LookupError):
                reopened.read(peer, uid)
            self.assertEqual(reopened.read(owner, uid)["body"], "周报的默认语言为英文。")
            with reopened.db() as db:
                for table in (*snapshots.EMPTY_AUTOMATION, "learn_installations", "learn_clients",
                              "learn_invites", "learn_epochs", "learn_settings"):
                    if table == "managed_cursor" and not db.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='managed_cursor'"
                    ).fetchone():
                        continue
                    self.assertFalse(db.execute("SELECT 1 FROM " + table).fetchone(), table)
                self.assertEqual(events.lookup(db, self.who, uid, 1)["id"], event["id"])
                self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
                self.assertFalse(events.claim(db, self.who, 1))
        with self.store.db() as db:
            self.assertTrue(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
            self.assertTrue(db.execute("SELECT 1 FROM learn_context_refs").fetchone())
        self.call.assert_not_called()

    def test_reject_modified_owner_body_and_revision(self):
        self.authorize()
        source = self.root / "copy"
        snapshots.backup(self.store, source)
        file = source / "recall.sqlite"
        raw = file.read_bytes()
        for sql in ("UPDATE notes SET owner='b'", "UPDATE notes SET body='changed'",
                    "UPDATE revisions SET record=json_set(record,'$.revision',2)",
                    "UPDATE memory_events SET previous_revision=5"):
            with self.subTest(sql=sql):
                file.write_bytes(raw)
                with closing(sqlite3.connect(file)) as db:
                    db.execute(sql)
                    db.commit()
                with self.assertRaises(ValueError):
                    snapshots.inspect(file)
        transfer = self.root / "portable"
        snapshots.export_json(self.store, transfer)
        data = transfer.read_bytes().replace("英文".encode(), "其他".encode(), 1)
        transfer.write_bytes(data)
        with self.assertRaises(ValueError):
            snapshots.restore_json(transfer, self.root / "bad", Stub(), sha256=hashlib.sha256(data).hexdigest())
        self.assertFalse((self.root / "bad").exists())

    def test_new_revision_and_due_review_before_backlog(self):
        for i in range(80):
            self.store.save(self.admin, dict(title=f"例子{i}", body="合成记录"))
        with self.store.db(True) as db:
            events.prepare(db, self.who, 1, limit=8, now=1)
            first, = events.claim(db, self.who, 1, limit=1, now=1)
            self.assertTrue(events.finish(db, self.who, first, "done", due=3))
        uid = self.store.save(self.admin, dict(title="新内容", body="未归项目"))["id"]
        self.store.save(self.admin, dict(id=uid, revision=1, title="修订", body="新内容"))
        with self.store.db(True) as db:
            events.prepare(db, self.who, 1, limit=8, now=3)
            jobs = events.claim(db, self.who, 1, limit=4, now=3)
            self.assertEqual((jobs[0]["note"], jobs[0]["revision"]), (uid, 2))
            self.assertIn("review", [e["trigger"] for e in jobs])
            seen = set()
            for _ in range(40):
                for event in jobs:
                    self.assertNotIn(event["id"], seen)
                    seen.add(event["id"])
                    self.assertTrue(events.finish(db, self.who, event, "done", due=100))
                if not events.has_work(db, self.who, 1, now=3):
                    break
                events.prepare(db, self.who, 1, limit=8, now=3)
                jobs = events.claim(db, self.who, 1, limit=4, now=3)
            self.assertEqual(len(seen), 81)
            self.assertFalse(events.has_work(db, self.who, 1, now=99))
            self.assertTrue(events.has_work(db, self.who, 1, now=100))
            self.assertEqual(events.prepare(db, self.who, 1, limit=4, now=100)["review"], 4)

    def test_existing_source_removed(self):
        uid, event = self.authorize()
        with self.store.db(True) as db:
            db.execute("DELETE FROM sources WHERE note_id=?", (uid,))
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
        managed_learning.batch(self.queue, True)
        self.call.assert_not_called()

    def test_existing_revised_and_membership_removed(self):
        uid, event = self.authorize()
        self.store.save(self.admin, dict(id=uid, revision=1, title="周报默认语言", body="周报的默认语言为英文。"))
        with self.store.db(True) as db:
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
            db.execute("DELETE FROM members WHERE project=? AND user=?", self.who)
            self.assertFalse(db.execute("SELECT 1 FROM automation_existing").fetchone())
            self.assertFalse(events.current(db, self.who, event))
            self.assertFalse(events.has_work(db, self.who, 1))
        self.call.assert_not_called()

    def test_pair_expiry_and_removal_revoke_dispatch(self):
        self.switch("managed", ["flash"])
        uid = self.store.save(self.codex, dict(title="排班偏好", body="周报使用中文。", kind="fact"))["id"]
        with self.store.db(True) as db:
            event = events.lookup(db, self.who, uid, 1)
            def allowed():
                return policy.cloud_allowed(db, self.who, self.queue, "flash", [event])
            self.assertTrue(allowed())
            db.execute("UPDATE clients SET expires=1 WHERE id=?", (self.codex["id"],))
            self.assertFalse(events.source_live(db, self.who, event))
            self.assertFalse(allowed())
            db.execute("UPDATE clients SET expires=0 WHERE id=?", (self.codex["id"],))
            self.assertTrue(allowed())
            db.execute("DELETE FROM learn_installations WHERE client=?", (self.codex["id"],))
            self.assertFalse(allowed())
        self.call.assert_not_called()

    def test_pre_event_history_does_not_block_first_new_commit(self):
        for i in range(120):
            self.store.save(self.admin, dict(title=f"历史偏好{i}", body="仅合成样本"))
        with self.store.db(True) as db:
            db.execute("DELETE FROM memory_events WHERE project=? AND owner=?", self.who)
            for now in range(1, 5):
                events.prepare(db, self.who, 1, limit=24, now=now)
                for item in events.claim(db, self.who, 1, limit=4, now=now):
                    self.assertTrue(events.finish(db, self.who, item, "done", due=5))
        fresh = self.store.save(self.admin, dict(title="最新偏好", body="默认中文"))
        with self.store.db(True) as db:
            events.prepare(db, self.who, 1, limit=24, now=5)
            batch = events.claim(db, self.who, 1, limit=4, now=5)
            self.assertEqual(batch[0]["note"], fresh["id"])
            self.assertEqual([r["trigger"] for r in batch],
                             ["incremental", "review", "historical", "historical"])

    def test_member_removal_cancels_existing_before_dispatch(self):
        _, event = self.authorize()
        with self.store.db(True) as db:
            self.assertTrue(db.execute("SELECT 1 FROM managed_tasks WHERE state='queued'").fetchone())
            db.execute("DELETE FROM members WHERE project=? AND user=?", self.who)
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [event]))
            self.assertFalse(db.execute("SELECT 1 FROM managed_tasks").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM automation_existing").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM learn_context_refs").fetchone())
        self.assertFalse(managed_learning.batch(self.queue, True))
        self.call.assert_not_called()
