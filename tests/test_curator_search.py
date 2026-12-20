import sqlite3
from types import SimpleNamespace
import unittest

import numpy as np

import curator_search


class CuratorSearch(unittest.TestCase):
    def test_batch_scope_semantic_and_title_only(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""ATTACH ':memory:' AS indexdb;
            CREATE TABLE indexdb.vectors(id TEXT PRIMARY KEY, model TEXT, rev INTEGER, v BLOB);""")
        cards = {}
        def add(uid, title, *, branch="main", topic="青山", owner="a", metadata=False, rev=1):
            event = dict(project="p", owner=owner, note=uid, revision=1, scope="private", status="active")
            cards[uid] = dict(id=uid, revision=1, event=event, title=title, kind="entity", record=None,
                              body="", metadata=metadata, topic=topic, branch=branch, bucket="entity",
                              explicit=False, project_keys=[topic])
            db.execute("INSERT INTO indexdb.vectors VALUES(?, 'fixture', ?, ?)",
                       (uid, rev, np.array([[1, 0], [0, 1]], dtype="<f4").tobytes()))

        add("root", "海图索引")
        add("vector", "航标目录")
        add("other", "海图索引", owner="b")
        add("fork", "海图索引", branch="Main")
        add("project", "海图索引", topic="南山")
        add("stale", "过期", rev=2)
        add("meta", "无关", metadata=True)
        add("title", "海图索引附录", metadata=True)
        store = SimpleNamespace(encoder=SimpleNamespace(key="fixture", dims=2))
        db.execute("PRAGMA query_only=ON")
        def hits(wide=False):
            index = curator_search.build(db, store, ("p", "a"), cards)
            return [c["id"] for c in curator_search.neighbors(index, cards["root"], wide=wide)]
        self.assertEqual(hits(), ["title", "vector"])
        for i in range(12):
            uid = f"extra{i}"
            cards[uid] = dict(cards["title"], id=uid, event=dict(cards["title"]["event"], note=uid))
        narrow = hits()
        self.assertEqual(len(narrow), 4)
        self.assertEqual(hits(True)[:4], narrow)
        self.assertEqual(len(hits(True)), 10)
