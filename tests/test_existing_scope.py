"""Existing private notes are separately consented. No imports or external inference."""

import json
import sqlite3
from unittest import TestCase

import test_automation_control as fixture

import automation_api as api
import automation_policy as policy
import learn_store
import managed_learning
import memory_events
import snapshots
from memory import digest, new_id, stamp


class ExistingScope(TestCase):
    who = fixture.SpaceControl.who
    setUp = fixture.SpaceControl.setUp
    cmd = fixture.SpaceControl.cmd
    switch = fixture.SpaceControl.switch

    def receipt(self, lane="memory", flags="[]", owner="a"):
        now, uid, key = stamp(), new_id(), digest(new_id())
        item = dict(id=uid, project="lab", owner="a", client="Migration", title="周报默认语言",
                    body="周报的默认语言为英文。", kind="preference", scope="private", status="active",
                    related="[]", revision=1, created=now, updated=now, idem=None, origin="id-" + key[:16])
        with self.store.db(True) as db:
            db.execute("INSERT INTO notes VALUES (" + ",".join(":" + k for k in item) + ")", item)
            db.execute("INSERT INTO revisions VALUES(?,?,?,?)", (uid, 1, json.dumps(item), item["client"]))
            self.store.index(db, item)
            db.execute("INSERT INTO sources VALUES(" + ",".join(["?"] * 18) + ")", (
                new_id(), key, digest(uid), "local", "[]", now, now, "lab", owner, "private",
                "preference", lane, item["title"], "", uid, "", flags, now))
        return uid

    def test_fixed_receipts_no_implied_grant_repair_or_portable_authority(self):
        uid = self.receipt()
        expected = dict(mode="managed", providers=["flash"], sources=[])
        self.switch(**expected)
        self.assertTrue(managed_learning.batch(self.queue, False))
        with self.store.db() as db:
            item = memory_events.lookup(db, self.who, uid, 1)
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [item]))
        selected = dict(**expected, existing=True)
        preview = self.cmd(api.Preview, op="preview", **selected)
        self.assertEqual(preview["existing"], dict(eligible=1, selected=1))
        self.assertNotIn(uid, json.dumps(preview))
        gen = self.switch(**selected)["generation"]
        self.assertTrue(self.switch(**selected)["unchanged"])
        self.assertTrue(managed_learning.batch(self.queue, False))
        with self.store.db() as db:
            self.assertTrue(policy.cloud_allowed(db, self.who, self.queue, "flash", [item]))
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "astra", [item]))
            self.assertEqual(db.execute("SELECT count(*) FROM managed_tasks WHERE state='queued'").fetchone()[0], 1)
        self.assertEqual(self.cmd(api.Overview, op="overview")["generation"], gen)
        bundle = self.root / "backup"
        snapshots.backup(self.store, bundle)
        with sqlite3.connect(bundle / "recall.sqlite") as db:
            self.assertFalse(db.execute("SELECT 1 FROM automation_existing").fetchone())
        new = self.receipt()
        with self.store.db(True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM automation_existing WHERE note=?", (new,)).fetchone())
            db.execute("UPDATE sources SET flags='[1]' WHERE note_id=?", (uid,))
            db.execute("UPDATE sources SET flags='[]' WHERE note_id=?", (uid,))
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [item]))
        managed_learning.batch(self.queue, True)
        self.call.assert_not_called()

    def test_bound_owner_receipt_and_content_change_supersede_preview(self):
        self.receipt("library")
        self.receipt(owner="b")
        self.receipt(flags='["hold"]')
        uid = self.receipt()
        choices = dict(mode="managed", providers=["flash"], existing=True)
        seen = self.cmd(api.Preview, op="preview", **choices)
        self.assertEqual(seen["existing"]["eligible"], 1)
        with self.store.db(True) as db:
            db.execute("UPDATE notes SET body='不同正文' WHERE id=?", (uid,))
        with self.assertRaises(learn_store.Stale):
            self.cmd(api.Apply, op="apply", consent=True, fingerprint=seen["fingerprint"], **choices)
        self.assertEqual(self.cmd(api.Preview, op="preview", **choices)["existing"]["eligible"], 0)
        with self.assertRaises(ValueError):
            self.switch("local", existing=True)
        self.call.assert_not_called()
