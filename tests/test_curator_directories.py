import tempfile
import unittest

import agent_queue
import curator_store as storage
from test_store import Store, Stub


class Directories(unittest.TestCase):
    def test_prefixes_and_evidence_changes(self):
        plans = {
            "a": {"paths": [["P", "B"], ["P", "A"], ["P", "A"], ["P"]]},
            "b": {"paths": [["P", "A", "X"], ["Z"]]},
            "old": {},
        }
        self.assertEqual(storage.directories(plans), [
            dict(path=["P"], count=2), dict(path=["P", "A"], count=2),
            dict(path=["P", "A", "X"], count=1), dict(path=["P", "B"], count=1),
            dict(path=["Z"], count=1),
        ])
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        agent_queue.Queue(store, None)
        who = ("lab", "a")
        with store.db(True) as db:
            db.execute("INSERT INTO discovery_index VALUES('lab','a','n',1,'P',3,'stage','')")
            before = storage.epoch(db, who)
            db.execute("UPDATE discovery_index SET decision=decision")
            self.assertEqual(storage.epoch(db, who), before)
            db.execute("UPDATE discovery_index SET decision='reject'")
            self.assertGreater(storage.epoch(db, who), before)
            before = storage.epoch(db, who)
            db.execute("""INSERT INTO evolution_edges VALUES
                          ('lab','a','edge','n',1,'peer',1,'conflict','open','{}','now')""")
            self.assertGreater(storage.epoch(db, who), before)
            self.assertEqual(storage.epoch(db, ("lab", "b")), 0)
