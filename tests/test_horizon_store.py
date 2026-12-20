import sqlite3
import unittest

import agent_ledger
import horizon_store


class HorizonStore(unittest.TestCase):
    def test_scope_watch_and_unmetered_calls(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(agent_ledger.SCHEMA + horizon_store.SCHEMA)
        who = ("lab", "a")
        self.assertIsNone(horizon_store.stats(db, who, 1)["tokens"])
        insert = """INSERT INTO horizon_jobs
            (job,project,owner,generation,signature,refs,goal,state,created,updated,due)
            VALUES(?,?,?,?,?,'[{"id":"x","revision":2},{"id":"y","revision":1}]','theme',?,1,1,0)"""
        for state in ("queued", "running", "watch", "done", "failed", "stale"):
            db.execute(insert, (state, *who, 1, state, state))
        db.execute(insert, ("old", *who, 0, "done", "done"))
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute(insert, ("duplicate", *who, 1, "done", "queued"))
        db.executemany("""INSERT INTO agent_ledger
            (project,owner,job,provider,model,day,max_tokens,status,input_tokens,output_tokens,total_tokens)
            VALUES(?,?,?,?,'test','2026-01-01',20,'ok',3,4,7)""", [
                (*who, "done", "astra"), (*who, "watch", "astra"), (*who, "stale", "astra"),
                (*who, "old", "astra"), (*who, "done", "flash"),
                ("lab", "b", "done", "astra"), ("other", "a", "done", "astra"),
            ])
        self.assertEqual(horizon_store.stats(db, who, 1),
                         dict(waiting=2, watching=1, done=1, failed=1, tokens=21))
        db.execute("""INSERT INTO agent_ledger(project,owner,job,provider,model,day,max_tokens)
                      VALUES('lab','a','running','astra','test','2026-01-01',20)""")
        db.execute("PRAGMA query_only=ON")
        self.assertIsNone(horizon_store.stats(db, who, 1)["tokens"])
