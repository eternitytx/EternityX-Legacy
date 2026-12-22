"""Synthetic private review decisions against the actual SQLite Store and indexes."""
import json
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch

import agent_queue
import draft_review
import file_guard
from memory import Store, stamp
import private_review_apply as votes
from test_agent_pipeline import PROVIDERS
from test_store import Stub


class ApplyVote(TestCase):
    who = ("sample", "owner")

    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.queue = agent_queue.Queue(self.store, None, providers=PROVIDERS)
        self.writer = self.store.auth(self.store.issue("owner", "sample", "Writer", "write", True))
        self.studio = self.store.auth(self.store.issue("owner", "sample", "Home", "studio", True))
        self.other = self.store.auth(self.store.issue("other", "sample", "Writer", "write", True))

    def head(self, uid):
        with self.store.db() as db:
            return dict(db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone())

    def create(self, body, *, actor=None, **kwargs):
        item = dict(title="蓝杉计划", body=body, kind="decision", status="draft")
        item.update(kwargs)
        return self.head(self.store.save(actor or self.writer, item)["id"])

    def vote(self, row, decision, target=None):
        args = (target["id"], target["revision"]) if target else ()
        with self.store.db(True) as db:
            return votes.apply(db, self.store, self.who, row, decision, *args)

    def local_archive(self, row):
        with self.store.db(True) as db:
            actor = dict(project="sample", user="owner", access="studio", private=1, client="Recall 本地终审")
            note = dict(row, revision=2, status="archived", updated=stamp())
            self.store._write_revision(db, actor, note, None)
            db.execute("INSERT INTO astra_dispositions VALUES(?,?,?,?,?,?,?,?,?)",
                       (*self.who, "draft", row["id"], 1, "restricted", "", "", time.time_ns()))
        return self.head(row["id"])

    def test_legacy_replay_and_dedup(self):
        original = self.create("需要在预算页面显示已获授权的用途。", event_id="sample-original")
        archived = self.local_archive(original)
        self.assertEqual(self.vote(archived, "accept")["revision"], 3)
        active = self.head(original["id"])
        self.assertEqual(active["status"], "active")
        self.assertEqual(active["idem"], original["idem"])
        self.assertEqual(self.store.read(self.writer, active["id"])["body"], original["body"])
        with self.assertRaises(votes.Conflict):
            self.vote(archived, "accept")
        second = self.create(active["body"], title="另一次相同摘要")
        with self.assertRaises(votes.Conflict):
            self.vote(second, "accept")
        self.assertEqual(self.vote(second, "duplicate", active)["related_revision"], 3)
        self.assertEqual(self.head(active["id"]), active)
        self.assertEqual(self.head(second["id"])["status"], "archived")
        with self.store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT count(*),sum(status='active') FROM notes").fetchone()), (2, 1))
            self.assertEqual([r[0] for r in db.execute(
                "SELECT action FROM memory_events WHERE note=? ORDER BY revision", (active["id"],))],
                ["create", "archive", "restore"])
            self.assertEqual([tuple(r) for r in db.execute("SELECT id,rev FROM indexdb.vectors")],
                             [(active["id"], 3)])

    def test_atomic_merge_supplement_replace(self):
        current = self.create("蓝杉计划采用双栏排版。", actor=self.studio, status="active")
        pending = self.create("左栏显示摘要，右栏保留图表。")
        write = self.store._write_revision

        def fail_second(db, actor, note, meta, **kwargs):
            if note["id"] == pending["id"]:
                raise RuntimeError("interrupted")
            write(db, actor, note, meta, **kwargs)

        with self.store.db(True) as db, patch.object(self.store, "_write_revision", side_effect=fail_second):
            # Catch inside the outer transaction, as a worker recording a retry would.
            with self.assertRaises(RuntimeError):
                votes.apply(db, self.store, self.who, pending, "merge", current["id"], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM memory_events").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT rev FROM indexdb.vectors").fetchone()[0], 1)
        self.assertEqual(self.head(current["id"]), current)
        self.assertEqual(self.head(pending["id"]), pending)
        self.assertEqual(self.vote(pending, "merge", current)["related_revision"], 2)
        merged = self.head(current["id"])
        self.assertEqual(merged["body"], current["body"] + "\n" + pending["body"])
        self.assertEqual(self.head(pending["id"])["status"], "archived")
        extra = self.create("图表统一使用蓝色。")
        with self.assertRaises(votes.Conflict):
            self.vote(extra, "supplement", current)
        self.vote(extra, "supplement", merged)
        updated = self.head(current["id"])
        self.assertEqual(updated["body"], merged["body"] + "\n" + extra["body"])
        replacement = self.create("最新决定只保留一列。")
        self.vote(replacement, "replace", updated)
        old = self.head(current["id"])
        self.assertEqual(old["status"], "archived")
        self.assertEqual(json.loads(old["related"]), [replacement["id"]])
        self.assertEqual(self.store.read(self.writer, replacement["id"])["body"], replacement["body"])
        with self.assertRaises(LookupError):
            self.store.read(self.writer, old["id"])
        with self.store.db() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM keywords")], [replacement["id"]])
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM indexdb.vectors")], [replacement["id"]])
            self.assertEqual(db.execute("SELECT count(*) FROM revisions WHERE note=?", (old["id"],)).fetchone()[0], 4)

    def test_private_scope_fences_and_untrusted_arguments(self):
        foreign = self.create("丙方资料。", actor=self.other, kind="fact", status="active")
        shared = self.create("共享材料。", actor=self.studio, status="active", scope="shared")
        branch = self.create("改为双周更新。", title="周期 · 分支 blue", actor=self.studio, status="active")
        locked = self.create("保留已锁定版本。", actor=self.studio, status="active")
        pending = self.create("蓝杉计划每周更新。", title="周期 · 分支 green")
        with self.store.db(True) as db:
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who, locked["id"]))
        for target in (foreign, shared, branch, locked):
            with self.assertRaises(votes.Conflict):
                self.vote(pending, "merge", target)
        with self.assertRaises(votes.Conflict):
            self.vote(dict(pending, body="未经核对的替代文本"), "accept")
        with self.assertRaises(votes.Conflict):
            self.vote(pending, "accept", branch)
        with self.assertRaises(votes.Conflict):
            self.vote(pending, "publish")
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.writer["id"],))
        with self.assertRaises(votes.Conflict):
            self.vote(pending, "accept")
        self.assertEqual(self.head(pending["id"]), pending)

    def test_late_replay_cannot_retire_a_newer_decision(self):
        target = self.create("现行决定采用周一。", actor=self.studio, status="active")
        pending = self.create("旧决定采用周二。", event_id="late-replay")
        proof = dict(id=pending["id"], event=pending["idem"], digest=draft_review.fingerprint(pending),
                     supported=True, evidence="verified", at="2021-02-02T01:00:00+00:00")
        with self.store.db(True) as db:
            db.execute("INSERT INTO draft_checks(project,owner,note,proof) VALUES(?,?,?,?)",
                       (*self.who, pending["id"], json.dumps(proof)))
        with self.assertRaises(votes.Conflict):
            self.vote(pending, "replace", target)
        self.assertEqual(self.head(target["id"]), target)
        self.assertEqual(self.head(pending["id"]), pending)

    def test_protected_value_appeared_after_submission(self):
        note = self.create(r'{"example":"\u5408\u6210\u6807\u8bb0"}')
        label = "合成标记".encode()
        key = b"x" * 32
        markers = key, {len(label): {file_guard.fingerprint(key, label)}}
        with patch.object(file_guard, "configured", return_value=markers):
            with self.assertRaises(votes.Conflict):
                self.vote(note, "accept")
        self.assertEqual(self.head(note["id"]), note)

    def test_explicit_negative_votes_and_owner_archive(self):
        for decision in ("reject", "archive"):
            note = self.create("这是一条本次任务的临时状态。")
            self.assertEqual(self.vote(note, decision)["outcome"], decision)
            self.assertEqual(self.head(note["id"])["status"], "archived")
        manual = self.create("已由本人决定归档。")
        self.store.save(self.studio, dict(id=manual["id"], revision=1, title=manual["title"],
                                          body=manual["body"], kind=manual["kind"], status="archived"))
        archived = self.head(manual["id"])
        with self.assertRaises(votes.Conflict):
            self.vote(archived, "accept")
        self.assertEqual(self.head(manual["id"]), archived)
