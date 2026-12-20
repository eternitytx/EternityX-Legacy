import json
import sqlite3
import unittest

import agent_ledger
import brain_store


class BrainStore(unittest.TestCase):
    def test_scoped_batches_and_partial_accounting(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(agent_ledger.SCHEMA + brain_store.SCHEMA)
        who = ("lab", "a")
        self.assertEqual(brain_store.overview(db, who, 1)["runs"], 0)
        for i, state in enumerate(("done", "stale", "queued", "failed", "running", "done", "done")):
            refs = [dict(id="private-id", revision=1)]
            if i == 6:
                refs.append(dict(id="peer", revision=2))
            db.execute("""INSERT INTO brain_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (f"job{i}", *who, 1, str(i), json.dumps(refs), 1, "decide", state,
                        '{"goal":"theme","action":"expand"}', '{}',
                        '{"decisions":[{"action":"file"},{"action":"hold"}]}',
                        "private-id" if i == 6 else "budget", i, i, 0))
        for i, (project, owner, generation) in enumerate((("lab", "b", 1), ("lab", "a", 2), ("x", "a", 1))):
            db.execute("""INSERT INTO brain_runs(job,project,owner,generation,signature,refs,
                       base_count,step,state,created,updated,due)
                       VALUES(?,?,?,?,'0','[]',0,'plan','queued',10,10,0)""",
                       (f"other{i}", project, owner, generation))
        for owner, job, provider in (("a", "job6-plan", "astra"), ("a", "job6-extract", "flash"),
                                     ("a", "job5-plan", "astra"), ("b", "job6-decide", "astra")):
            db.execute("""INSERT INTO agent_ledger(project,owner,job,provider,model,day,max_tokens)
                       VALUES('lab',?,?,?,'private-id','2026-01-01',20)""", (owner, job, provider))
        db.execute("""UPDATE agent_ledger SET status='ok',input_tokens=2,output_tokens=3,total_tokens=5
                      WHERE provider='astra'""")
        db.execute("PRAGMA query_only=ON")
        result = brain_store.overview(db, who, 1)
        self.assertNotIn("private-id", str(result))
        recent = result.pop("recent")
        self.assertEqual(result, dict(runs=7, completed=3, waiting=2, failed=1, expanded=1, filed=3))
        self.assertEqual([r["updated"] for r in recent], [6, 5, 4, 3, 2, 1])
        self.assertEqual([s["step"] for s in recent[0]["steps"]], ["plan", "extract"])
        self.assertEqual([r["tokens"] for r in recent[:3]], [None, 5, None])
        self.assertEqual(recent[0]["added"], 1)
