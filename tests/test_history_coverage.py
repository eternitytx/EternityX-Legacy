import json
from unittest import TestCase

import automation_existing
import history_coverage
import test_existing_scope as fixture


class HistoryCoverage(TestCase):
    who = fixture.ExistingScope.who
    setUp = fixture.ExistingScope.setUp
    receipt = fixture.ExistingScope.receipt

    def test_current_primary_sources_and_successful_calls(self):
        a, b, c, d, e = [self.receipt() for _ in range(5)]
        channels = {a: (1, "original"), b: (1, "excerpt"), c: (1, "concepts"),
                    d: (1, "sensitive"), e: (1, "original")}
        with self.store.db(True) as db:
            automation_existing.bind(db, self.who, 3, automation_existing.verified(db, self.who))
            db.execute("UPDATE automation_existing SET fingerprint='changed' WHERE note=?", (e,))
            refs = json.dumps([dict(id=uid, revision=rev) for uid, rev in
                               [(a, 1), (b, 2), (d, 1), (e, 1), (c, 1)]])
            one = json.dumps([dict(id=b, revision=1)])
            for job, gen, raw, base, state, step in [
                ("p", 3, refs, 4, "done", "decide"), ("q", 3, refs, 4, "done", "decide"),
                ("w", 3, one, 1, "running", "plan"), ("f", 3, one, 1, "failed", "plan"),
                ("old", 2, one, 1, "done", "decide")]:
                db.execute("""INSERT INTO brain_runs(job,project,owner,generation,signature,refs,
                    base_count,state,step,created,updated,due) VALUES(?,'lab','a',?,?,?,?,?,?,0,0,0)""",
                    (job, gen, job, raw, base, state, step))
            for job, raw in (("h", refs), ("unmetered", one)):
                db.execute("""INSERT INTO horizon_jobs(job,project,owner,generation,signature,refs,
                    goal,state,created,updated,due) VALUES(?,'lab','a',3,?,?,'theme','watch',0,0,0)""",
                    (job, job, raw))
            db.executemany("""INSERT INTO agent_ledger(project,owner,job,provider,model,day,max_tokens,status)
                VALUES('lab',?,?,'astra','test','2026-01-01',10,'ok')""",
                [("a", "p-plan"), ("a", "q-plan"), ("a", "old-plan"), ("b", "w-plan"), ("a", "h")])
            db.execute("PRAGMA query_only=ON")
            self.assertEqual(history_coverage.summary(db, self.who, 3, channels),
                             dict(total=5, authorized=4, original=1, excerpt=1, concepts=1, eligible=3,
                                  planned=1, completed=1, waiting=1, failed=1, cross=2,
                                  counts={"scope": 1, "sensitive": 1}))
