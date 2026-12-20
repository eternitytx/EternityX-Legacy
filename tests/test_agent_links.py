"""Exercise manual edges against synthetic queue rows, revisions and a local vector stub."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import agent_links as links
import agent_queue
import agent_tools as tools
import library
from memory import Store, new_id
from test_agent_lookup import Encoder, record


class LinkTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(home, Encoder())
        self.identity = ("space", "alice")
        self.actor = self.studio()
        with self.store.db() as db:
            db.executescript(agent_queue.SCHEMA)
            db.executescript(links.SCHEMA)
            db.executescript(links.SCHEMA)

    def studio(self, user="alice", project="space"):
        return self.store.auth(self.store.issue(user, project, "Studio", "studio", True))

    def note(self, old=None, actor=None, **extra):
        data = dict(title="复核", body="排班冲突复现")
        if old:
            data.update(id=old["id"], revision=old["revision"])
        return self.store.save(actor or self.actor, dict(data, **extra))

    def job(self, source, target, *, state="ready", result=None, **override):
        finding = dict(rule="related", op="inspect", source=1, target=tools.ref(target))
        finding.update(override)
        uid = new_id()
        with self.store.db(True) as db:
            db.execute(
                """INSERT INTO agent_jobs(id,project,owner,mode,goal,refs,state,created,updated,result)
                   VALUES(?,?,?,'local','organize',?,?,'now','now',?)""",
                (uid, *self.identity, json.dumps([tools.ref(source)]), state,
                 json.dumps(result if result is not None else dict(findings=[finding]))),
            )
            return db.execute("SELECT * FROM agent_jobs WHERE id=?", (uid,)).fetchone()

    def act(self, job, fn=links.link, slot=0, actor=None):
        with self.store.db(True) as db:
            fn(db, self.store, actor or self.actor, job, slot)

    def history(self, job, identity=None):
        with self.store.db() as db:
            db.execute("BEGIN")
            return links.changes(db, identity or self.identity, job)

    def row(self, note):
        with self.store.db() as db:
            n = dict(db.execute("SELECT * FROM notes WHERE id=?", (note["id"],)).fetchone())
            n["record"] = tools.record_for(db, n)
            return n

    def test_real_finding_single_edge_provenance_and_undo(self):
        old = self.note(body="独立记录")
        target = self.note(title="蓝色", body="排班冲突", record=record())
        source = self.note(record=dict(record(), certainty="confirmed"), related=[old["id"]],
                           event_id="event1", session="example")
        with self.store.db(True) as db:
            db.execute("""INSERT INTO sources VALUES
                ('s','k','h','demo','[]','day','now','space','alice','private','event','memory',
                 '复核','复核',?,'c','[]','now')""", (source["id"],))
            selection = tools.load(db, self.identity, [tools.ref(source)])
        result = tools.check(self.store, self.identity, selection, [], lambda: True)
        self.assertEqual(result["findings"][0]["rule"], "related")
        job = self.job(source, target, result=result)
        before, other = self.row(source), self.row(target)
        provenance = library.provenance(self.store, self.actor, source["id"])
        self.assertTrue(provenance)
        for action, rev, related in ((links.link, 2, [old["id"], target["id"]]),
                                     (links.undo, 3, [old["id"]])):
            self.act(job, action)
            current = self.row(source)
            self.assertEqual(current, dict(before, revision=rev, updated=current["updated"],
                                           related=json.dumps(related)))
            self.assertEqual(self.row(target), other)
            self.assertEqual(library.provenance(self.store, self.actor, source["id"]), provenance)
            change, = self.history(job)
            self.assertEqual(change, dict(slot=0, note=source["id"], target=target["id"],
                                          revision=rev, applied=change["applied"],
                                          reverted=change["reverted"], can_undo=rev == 2))
            self.assertEqual(bool(change["reverted"]), rev == 3)
            with self.assertRaises(tools.Obsolete):
                self.act(job, action)
        with self.assertRaises(tools.Obsolete):
            self.act(job)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT rev FROM indexdb.vectors WHERE id=?",
                                        (source["id"],)).fetchone()[0], 3)

    def test_scope_status_group_and_capacity(self):
        source, target = self.note(), self.note()
        for bad in (self.note(status="draft"), self.note(status="archived"), self.note(scope="shared"),
                    self.note(actor=self.studio("bob")), self.note(actor=self.studio(project="other")),
                    self.note(record=record()), self.note(related=[source["id"]])):
            for a, b in ((source, bad), (bad, source)):
                with self.assertRaises(tools.Obsolete):
                    self.act(self.job(a, b))
        dossier = self.note(record=record())
        for meta in (record(branch="Work"), record(topic="其他")):
            with self.assertRaises(tools.Obsolete):
                self.act(self.job(dossier, self.note(record=meta)))
        full = self.note(related=[self.note()["id"] for _ in range(20)])
        for a, b in ((source, source), (full, target)):
            with self.assertRaises(tools.Obsolete):
                self.act(self.job(a, b))

    def test_invalid_slots_stale_result_and_deleted_job(self):
        source, target = self.note(), self.note()
        for kwargs in (dict(rule="duplicate"), dict(op="draft"), dict(state="checking"),
                       dict(result={}), dict(result={"findings": []}), dict(result={"findings": [
                           dict(rule="related", op="inspect", source=0, target=tools.ref(target))]})):
            with self.assertRaises(tools.Obsolete):
                self.act(self.job(source, target, **kwargs))
        job = self.job(source, target)
        for slot in (-1, True, 1, 2**64):
            with self.assertRaises(tools.Obsolete):
                self.act(job, slot=slot)
        with self.store.db(True) as db:
            db.execute("UPDATE agent_jobs SET result='{}' WHERE id=?", (job["id"],))
        with self.assertRaises(tools.Obsolete):
            self.act(job)
        job = self.job(source, target)
        self.act(job)
        with self.store.db(True) as db:
            db.execute("DELETE FROM agent_jobs WHERE id=?", (job["id"],))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM agent_links").fetchone()[0], 0)
        with self.assertRaises(tools.Obsolete):
            self.act(job, links.undo)

    def test_multiple_slots_keep_original_bindings(self):
        a, b, c, d = [self.note() for _ in range(4)]
        findings = [
            dict(rule="related", op="inspect", source=pos, target=tools.ref(target))
            for pos, target in ((1, b), (2, a), (3, d))
        ]
        job = self.job(a, b, result=dict(findings=findings))
        with self.store.db(True) as db:
            refs = json.dumps([tools.ref(n) for n in (a, b, c)])
            db.execute("UPDATE agent_jobs SET refs=? WHERE id=?", (refs, job["id"]))
            job = db.execute("SELECT * FROM agent_jobs WHERE id=?", (job["id"],)).fetchone()
        self.act(job)
        with self.assertRaises(tools.Obsolete):
            self.act(job, slot=1)
        self.act(job, slot=2)
        self.assertEqual([row["slot"] for row in self.history(job)], [0, 2])
        self.act(job, links.undo)
        with self.assertRaises(tools.Obsolete):
            self.act(job, slot=1)
        self.assertEqual([row["can_undo"] for row in self.history(job)], [False, True])
        self.assertEqual(json.loads(self.row(c)["related"]), [d["id"]])
        self.act(job, links.undo, slot=2)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT refs FROM agent_jobs WHERE id=?",
                                        (job["id"],)).fetchone()[0], refs)

    def test_revoke_and_wrong_identity(self):
        job = self.job(self.note(), self.note())
        for actor in (self.studio("bob"), self.studio(project="other"),
                      dict(self.actor, private=False), dict(self.actor, access="write")):
            with self.assertRaises(tools.Obsolete):
                self.act(job, actor=actor)
        self.act(job)
        self.assertFalse(self.history(job, ("space", "bob")))
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.actor["id"],))
        with self.assertRaises(tools.Obsolete):
            self.act(job, links.undo)

    def test_either_endpoint_edited_before_link_or_undo(self):
        for idx in (0, 1):
            for reverting in (False, True):
                pair = [self.note(), self.note()]
                job = self.job(*pair)
                if reverting:
                    self.act(job)
                self.note(self.row(pair[idx]), body="后续修订")
                before = [self.row(n) for n in pair]
                with self.assertRaises(tools.Obsolete):
                    self.act(job, links.undo if reverting else links.link)
                self.assertEqual([self.row(n) for n in pair], before)
                if reverting:
                    self.assertFalse(self.history(job)[0]["can_undo"])

    def test_rollback_and_concurrent_replay(self):
        source, target = self.note(), self.note()
        job = self.job(source, target)
        with patch.object(self.store, "index", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.act(job)
        self.assertEqual(self.row(source)["revision"], 1)
        self.assertEqual(self.history(job), [])

        def invoke(fn):
            try:
                self.act(job, fn)
                return True
            except tools.Obsolete:
                return False

        with ThreadPoolExecutor(max_workers=4) as pool:
            for fn in (links.link, links.undo):
                self.assertEqual(sum(pool.map(invoke, [fn] * 4)), 1)
        self.assertEqual(self.row(source)["revision"], 3)
