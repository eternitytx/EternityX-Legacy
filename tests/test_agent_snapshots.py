"""Offline backup and reopen against synthetic queue, policy, plan and ledger schemas."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import agent_ledger as ledger
import agent_plans as plans
import agent_policy as policy
import agent_queue as queue
from memory import Store, stamp
import snapshots
from test_store import Stub

WHO = ("demo", "A")
SCHEMA = queue.SCHEMA + policy.SCHEMA + plans.SCHEMA + ledger.SCHEMA


class AgentSnapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "source", Stub())
        self.copy = self.root / "snapshot"
        self.out = self.root / "reopened"
        self.file = self.copy / "recall.sqlite"
        self.config = self.enterContext(patch("agent_config.load", side_effect=AssertionError("live config")))
        self.remote = self.enterContext(patch("httpx.Client", side_effect=AssertionError("network")))
        self.token = self.store.issue("A", "demo", "writer", "write", True, network=True)
        self.actor = self.store.auth(self.token)
        self.note = self.store.save(self.actor, dict(title="示例", body="仅本地"))

    def job(self, db, state):
        db.execute(
            """INSERT INTO agent_jobs(id,project,owner,mode,goal,refs,session,binding,
               requested,state,created,updated,result) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (state, *WHO, "astra", "organize", json.dumps([[self.note["id"], 1]]),
             "session-marker", "binding-marker", "request-marker-" + state,
             state, stamp(), stamp(), '{"findings":[]}' if state == "ready" else None),
        )

    def populate(self):
        self.limits = policy.Limits(task_tokens=8012, rounds=1)
        with self.store.db(True) as db:
            db.executescript(SCHEMA)
            for state in (*queue.PENDING, "ready", "failed", "cancelled", "stale"):
                self.job(db, state)
            db.execute("INSERT INTO agent_watch VALUES(?,?,?)", (*WHO, stamp()))
            db.execute(
                """INSERT INTO agent_plans VALUES('plan-marker',?,?,'deep',?,'astra',
                   1440,'plan-binding',?,0,0,1)""", (*WHO, self.actor["id"], stamp())
            )
            db.execute("INSERT INTO agent_inbox VALUES('plan-marker',?,1)", (self.note["id"],))
            db.execute("INSERT INTO agent_origins VALUES('queued','plan-marker','deep')")
            db.execute("INSERT INTO agent_origins VALUES('ready','plan-marker','deep')")
            db.execute("INSERT INTO agent_settings VALUES(?,?,?,?)",
                       (*WHO, self.limits.model_dump_json(), stamp()))
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*WHO, self.note["id"]))
            db.execute("INSERT INTO agent_changes VALUES('ready',0,'draft',?,1,?,NULL,NULL)",
                       (self.note["id"], stamp()))
            for job in ("ready", "thinking"):
                ledger.reserve(db, WHO, job, "astra", "fixture", 200, self.limits.model_dump())
                db.execute("INSERT INTO agent_dispatch(job,provider,started) VALUES(?,'astra',?)",
                           (job, stamp()))
            ledger.finish(db, WHO, "ready", "astra", "ok",
                          dict(input_tokens=12, output_tokens=7, total_tokens=19), 17)
            db.execute("CREATE TABLE agent_links(job TEXT, note TEXT)")
            db.execute("INSERT INTO agent_links VALUES('ready',?)", (self.note["id"],))

    def test_backup_restore_reopen(self):
        self.populate()
        info = snapshots.backup(self.store, self.copy)
        self.assertEqual(snapshots.inspect(self.file), info)
        self.assertEqual(set(p.name for p in self.copy.iterdir()), {"recall.sqlite", "manifest.json"})
        for table in ("agent_plans", "agent_watch", "agent_origins", "agent_inbox"):
            self.assertEqual(info["counts"][table], 0)
        self.assertEqual(info["counts"]["agent_links"], 1)
        self.assertEqual(info["counts"]["agent_jobs"], 4)
        self.assertEqual(info["counts"]["agent_ledger"], 2)
        self.assertNotIn(self.note["id"], json.dumps(info))
        raw = self.file.read_bytes()
        for marker in ("session-marker", "binding-marker", "request-marker", "plan-marker",
                       "plan-binding", self.actor["id"], self.token):
            self.assertNotIn(marker.encode(), raw)
        self.assertEqual(snapshots.restore(self.copy, self.out, Stub()), info)
        reopened = Store(self.out, Stub())
        with self.assertRaises(PermissionError):
            reopened.auth(self.token)
        with reopened.db() as db:
            db.executescript(SCHEMA)
            for table in ("agent_plans", "agent_watch", "agent_origins", "agent_inbox",
                          "clients", "network_grants"):
                self.assertIsNone(db.execute("SELECT 1 FROM " + table).fetchone())
            rows = db.execute("SELECT state,session,binding,requested FROM agent_jobs").fetchall()
            self.assertEqual({tuple(row) for row in rows}, {
                (state, None, None, None) for state in ("ready", "failed", "stale", "cancelled")
            })
            self.assertEqual(db.execute("SELECT result FROM agent_jobs WHERE state='ready'").fetchone()[0],
                             '{"findings":[]}')
            self.assertEqual(db.execute("SELECT job FROM agent_changes").fetchone()[0], "ready")
            self.assertEqual(db.execute("SELECT note FROM agent_links").fetchone()[0], self.note["id"])
            self.assertEqual(policy.read(db, WHO), self.limits)
            with self.assertRaises(PermissionError):
                policy.ensure_allowed(db, WHO, [self.note])
            rows = db.execute("SELECT job,status,total_tokens,max_tokens FROM agent_ledger ORDER BY seq")
            self.assertEqual([tuple(row) for row in rows],
                             [("ready", "ok", 19, 200), ("thinking", "interrupted", None, 200)])
            self.assertEqual(policy.steps(db, WHO, "ready")[0]["elapsed_ms"], 17)
        self.assertFalse(plans.tick(reopened, lambda *_: self.fail("no provider should be resolved")))
        self.config.assert_not_called()
        self.remote.assert_not_called()
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_plans").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT status FROM agent_ledger WHERE job='thinking'").fetchone()[0],
                             "running")
            self.assertEqual(db.execute("SELECT state FROM agent_jobs WHERE id='queued'").fetchone()[0],
                             "queued")
        self.store.auth(self.token)

    def reseal(self, sql):
        # Simulate a valid checksum and counts supplied alongside unsafe content.
        manifest = json.loads((self.copy / "manifest.json").read_bytes())
        with closing(sqlite3.connect(self.file)) as db:
            db.execute(sql)
            db.commit()
            for name in manifest["counts"]:
                manifest["counts"][name] = db.execute("SELECT count(*) FROM " + name).fetchone()[0]
        manifest["sha256"] = hashlib.sha256(self.file.read_bytes()).hexdigest()
        (self.copy / "manifest.json").write_text(json.dumps(manifest))

    def test_reject_resealed_unsafe_snapshot(self):
        self.populate()
        snapshots.backup(self.store, self.copy)
        pristine = self.file.read_bytes()
        for sql in (
            "INSERT INTO agent_watch VALUES('p','a','now')",
            "INSERT INTO agent_plans VALUES('p','p','a','deep','c','astra',15,'b','t',0,0,0)",
            "INSERT INTO agent_inbox VALUES('p','n',1)",
            "INSERT INTO agent_origins VALUES('ready','p','weekly')",
            "UPDATE agent_jobs SET state='queued'",
            "UPDATE agent_jobs SET session='s'",
            "UPDATE agent_jobs SET binding='b'",
            "UPDATE agent_jobs SET requested='r' WHERE id='ready'",
            "UPDATE agent_ledger SET status='running' WHERE job='thinking'",
            """UPDATE agent_settings SET settings='{"enabled":true}'""",
        ):
            with self.subTest(sql=sql):
                self.file.write_bytes(pristine)
                self.reseal(sql)
                with self.assertRaises(ValueError):
                    snapshots.restore(self.copy, self.out, Stub())
                self.assertFalse(self.out.exists())
                self.assertFalse(list(self.root.glob(".restore-*")))

    def test_legacy_request_removed_only_after_verification(self):
        with self.store.db(True) as db:
            db.executescript(queue.SCHEMA)
            self.job(db, "ready")
        snapshots.backup(self.store, self.copy)
        self.reseal("UPDATE agent_jobs SET requested='old-request-marker'")
        raw = self.file.read_bytes()
        self.file.write_bytes(raw + b"tamper")
        with self.assertRaises(ValueError):
            snapshots.restore(self.copy, self.out, Stub())
        self.file.write_bytes(raw)
        snapshots.restore(self.copy, self.out, Stub())
        self.assertEqual(raw, self.file.read_bytes())
        self.assertNotIn(b"old-request-marker", (self.out / "recall.sqlite").read_bytes())
        with Store(self.out, Stub()).db() as db:
            self.assertEqual(tuple(db.execute("SELECT state, requested FROM agent_jobs").fetchone()),
                             ("ready", None))

    def test_no_agent_tables(self):
        info = snapshots.backup(self.store, self.copy)
        self.assertFalse(any(name.startswith("agent_") for name in info["counts"]))
        self.assertEqual(snapshots.restore(self.copy, self.out, Stub()), info)

    def test_ledger_without_queue(self):
        with self.store.db(True) as db:
            db.executescript(ledger.SCHEMA)
            ledger.reserve(db, WHO, "lonely", "flash", "fixture", 100, policy.Limits().model_dump())
        info = snapshots.backup(self.store, self.copy)
        self.assertEqual(info["counts"]["agent_ledger"], 1)
        self.assertNotIn("agent_jobs", info["counts"])
        snapshots.restore(self.copy, self.out, Stub())
        with Store(self.out, Stub()).db() as db:
            self.assertEqual(tuple(db.execute("SELECT status,max_tokens FROM agent_ledger").fetchone()),
                             ("interrupted", 100))

    def test_unknown_agent_state_does_not_silently_discard_history(self):
        with self.store.db(True) as db:
            db.executescript(queue.SCHEMA)
            self.job(db, "future-state")
        with self.assertRaises(ValueError):
            snapshots.backup(self.store, self.copy)
        self.assertFalse(self.copy.exists())
        self.assertFalse(list(self.root.glob(".snapshot-*")))
