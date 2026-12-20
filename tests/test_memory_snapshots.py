"""Isolated portable restore of synthetic current revisions, source files and jobs."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import library
import learn_store
import managed_learning
import memory_events as events
from memory import Store
import snapshots
from test_store import Stub


WHO = ("lab", "a")


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root / "live", Stub())
        self.token = self.store.issue("a", "lab", "Hermes", "write", True)
        self.writer = self.store.auth(self.token)
        self.admin = self.store.auth(self.store.issue("a", "lab", "Studio", "studio", True))
        self.store.issue("b", "lab", "Codex", "read", True)
        note = self.store.save(self.writer, dict(title="青枫试运行", body="试运行先用甲机。"))
        self.uid = note["id"]
        self.store.save(self.admin, dict(id=self.uid, revision=1, title="青枫试运行",
                                         body="改用乙机。" + "保留测试记录。" * 180))
        self.second = self.store.save(self.admin, dict(
            title="周报", kind="preference", body="默认用中文输出周报。", related=[self.uid],
        ))
        self.raw = b"isolated-attachment-test"
        with self.store.db() as db:
            db.executescript(learn_store.SCHEMA + managed_learning.SCHEMA)
            db.execute("INSERT INTO managed_capture VALUES('no-transfer',1)")
            db.execute("""INSERT INTO managed_tasks(job,project,owner,generation,task,provider,route,
                          trigger,fingerprint,binding,state,reason,created,updated)
                          VALUES('test',?,?,1,'audit','flash','route','incremental','f',
                                 'no-transfer','queued','','','')""", WHO)
            db.execute("INSERT INTO managed_refs VALUES('test',0,'e',?,2,0,10)", (self.uid,))
            db.execute("INSERT INTO automation_modes VALUES(?,?,'managed',1,'{}','{}','now')", WHO)
            db.execute("INSERT INTO automation_activity VALUES(?,1,'{}',1)", (self.writer["id"],))
            db.execute("INSERT INTO automation_history VALUES(?,?,1,'legacy','managed','{}',1,'now')", WHO)
            db.execute("""INSERT INTO sources VALUES('attachment','fixture',?,'local','[]','','',
                          ?,?,'private','test','asset','合成附件','','','','[]','')""",
                       (hashlib.sha256(self.raw).hexdigest(), *WHO))
            db.execute("INSERT INTO source_blobs VALUES('attachment','image/png',?)", (self.raw,))
            events.prepare(db, WHO, 1)
            events.claim(db, WHO, 1, limit=1)
        self.snap = self.root / "portable"
        self.target = self.root / "trial"

    def check_recovery(self):
        reopened = Store(self.target, Stub())
        with self.assertRaises(PermissionError):
            reopened.auth(self.token)
        owner = reopened.auth(reopened.issue("a", "lab", "New", "studio", True, register=False))
        other = reopened.auth(reopened.issue("b", "lab", "Other", "read", True, register=False))
        with self.assertRaises(LookupError):
            reopened.read(other, self.uid)
        self.assertEqual(reopened.read(owner, self.second["id"])["related"], [self.uid])
        self.assertIn("改用乙机", reopened.read(owner, self.uid)["body"])
        self.assertEqual(reopened.search(owner, "青枫试运行")[0]["id"], self.uid)
        self.assertEqual(library.asset(reopened, owner, "attachment")[1], self.raw)
        with reopened.db() as db:
            original = db.execute("SELECT record FROM revisions WHERE note=? AND revision=1",
                                  (self.uid,)).fetchone()
            self.assertIn("甲机", json.loads(original[0])["body"])
            for table in snapshots.EMPTY_AUTOMATION:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            self.assertEqual(events.stats(db, WHO)["events"], 3)
            self.assertFalse(any(e["client"] for e in events.changes(db, WHO)))
            self.assertFalse(events.claim(db, WHO, 1))
            self.assertEqual(db.execute("SELECT count(*) FROM indexdb.vectors").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM keywords").fetchone()[0], 2)

    def test_offline_recovery_preserves_revisions_not_authority(self):
        info = snapshots.backup(self.store, self.snap)
        self.assertEqual(info, snapshots.inspect(self.snap / "recall.sqlite"))
        self.assertEqual(info["schema"], 2)
        self.assertEqual(info["counts"]["memory_events"], info["counts"]["revisions"])
        self.assertEqual(info["counts"]["memory_work"], 0)
        self.assertEqual(info["counts"]["source_blobs"], 1)
        raw = (self.snap / "recall.sqlite").read_bytes()
        for value in (self.token, self.writer["id"], "no-transfer"):
            self.assertNotIn(value.encode(), raw)
        self.assertEqual(snapshots.restore(self.snap, self.target, Stub()), info)
        self.check_recovery()
        with self.store.db() as db:
            self.assertEqual(events.stats(db, WHO)["running"], 1)
            self.assertEqual(db.execute("SELECT mode FROM automation_modes").fetchone()[0], "managed")
            self.assertTrue(events.lookup(db, WHO, self.uid, 1)["client"])

    def test_reject_reintroduced_authority_and_damaged_attachment(self):
        snapshots.backup(self.store, self.snap)
        file = self.snap / "recall.sqlite"
        raw = file.read_bytes()
        for statement in (
            "INSERT INTO automation_modes VALUES('lab','a','managed',1,'{}','{}','now')",
            "INSERT INTO managed_capture VALUES('queued',1)",
            "UPDATE memory_events SET client='old-bound-device'",
            "UPDATE source_blobs SET data=x'01'",
            "DELETE FROM source_blobs",
        ):
            with self.subTest(statement=statement):
                file.write_bytes(raw)
                with closing(sqlite3.connect(file)) as db:
                    db.execute(statement)
                    db.commit()
                with self.assertRaises(ValueError):
                    snapshots.inspect(file)
        self.assertFalse(self.target.exists())

    def test_pinned_json_round_trip_and_untrusted_table_rejection(self):
        transfer = self.root / "portable.json"
        info = snapshots.export_json(self.store, transfer)
        original = transfer.read_bytes()
        header = json.loads(original)[0]
        self.assertEqual(header["format"], "recall-portable/1")
        self.assertEqual(info["sha256"], hashlib.sha256(original).hexdigest())
        self.assertNotIn("clients", header["tables"])
        self.assertNotIn("automation_modes", header["tables"])
        self.assertNotIn("astra_semantic_reviews", header["tables"])
        self.assertNotIn("astra_semantic_jobs", header["tables"])
        self.assertNotIn(self.token.encode(), original)
        self.assertNotIn(self.writer["id"].encode(), original)
        with self.assertRaises(ValueError):
            snapshots.restore_json(transfer, self.target, Stub(), sha256="0" * 64)
        self.assertFalse(self.target.exists())
        tampered = original.replace(b'"members":', b'"clients":', 1)
        transfer.write_bytes(tampered)
        with self.assertRaises(ValueError):
            snapshots.restore_json(transfer, self.target, Stub(), sha256=hashlib.sha256(tampered).hexdigest())
        self.assertFalse(self.target.exists())
        transfer.write_bytes(original)
        self.assertEqual(snapshots.restore_json(transfer, self.target, Stub(), sha256=info["sha256"]), info)
        with closing(sqlite3.connect(self.target / "recall.sqlite")) as restored:
            self.assertFalse(restored.execute("SELECT 1 FROM curator_dirty LIMIT 1").fetchone())
        self.check_recovery()
        with self.assertRaises(FileExistsError):
            snapshots.restore_json(transfer, self.target, Stub(), sha256=info["sha256"])
        self.assertEqual(transfer.read_bytes(), original)
