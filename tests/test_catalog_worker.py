"""Synthetic private classification, with no resolver, host identity or model dependency."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import catalog_worker as worker
from memory import Store
from test_store import Stub


class CatalogWorker(TestCase):
    def test_rotation_incremental_resume_review_and_revoke(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Store(root, Stub())
        a, b = [store.auth(store.issue(u, "lab", "Studio", "studio", True)) for u in ("a", "b")]
        with store.db() as db:
            db.executescript(worker.SCHEMA)
            db.executemany("INSERT INTO automation_modes VALUES('lab',?,?,1,'{}','{}','now')",
                           [("a", "local"), ("b", "managed")])

        def save(c, **extra):
            return store.save(c, dict(title="合成项目", body="不会复制到索引。", **extra))["id"]

        history = [save(a) for _ in range(10)]
        with store.db(True) as db:
            db.execute("UPDATE memory_events SET action='historical'")
        latest, restricted = save(a), save(b)
        save(a, status="draft")
        seen = []

        def resolve(db, who, event, hints):
            seen.append(event["note"])
            if event["note"] != restricted:
                return dict(bucket="project", topic="青枫", reason="已核实项目")

        self.enterContext(patch.dict(sys.modules, auto_catalog=SimpleNamespace(resolve=resolve)))
        self.assertTrue(worker.tick(store))
        self.assertEqual(seen[0], latest)
        self.assertEqual(len(seen), worker.BATCH)
        self.assertTrue(worker.tick(store))
        self.assertEqual(seen[-1], restricted)
        store = Store(root, Stub())
        self.assertTrue(worker.tick(store))
        self.assertFalse(worker.tick(store))
        self.assertCountEqual(seen, history + [latest, restricted])
        with store.db(True) as db:
            self.assertEqual(tuple(db.execute("SELECT bucket,topic,reason FROM catalog_entries WHERE owner='b'").fetchone()),
                             ("", "", ""))
            db.execute("UPDATE catalog_entries SET updated=0 WHERE note=?", (latest,))
        self.assertTrue(worker.tick(store))
        self.assertEqual(seen.count(latest), 2)
        save(a, id=latest, revision=1, status="archived")
        with store.db(True) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM catalog_entries WHERE note=?", (latest,)).fetchone())
            db.execute("UPDATE automation_modes SET mode='paused' WHERE owner='a'")
            db.execute("DELETE FROM members WHERE user='b'")
            self.assertIsNone(db.execute("SELECT 1 FROM catalog_entries").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0], 13)
