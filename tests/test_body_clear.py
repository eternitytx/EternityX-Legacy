import tempfile
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from body_clear import clear_body
from memory import Store
from test_store import Stub
import snapshots


class BodyClear(TestCase):
    def test_atomic_clear(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = Store(root / "store", Stub())
        actor = store.auth(store.issue("owner", "space", "Studio", "studio", True))
        other = store.auth(store.issue("other", "space", "Studio", "studio", True))
        uid = store.save(actor, dict(title="保留标题", body="初始内容"))["id"]
        store.save(actor, dict(id=uid, revision=1, title="保留标题", body="更新内容"))
        second = store.save(actor, dict(title="旁项", body="保持不变"))["id"]

        def clear(user=actor, confirmed=True):
            with store.db(True) as db:
                return clear_body(store, db, user, uid, 2, confirmed=confirmed)

        with self.assertRaises(PermissionError):
            clear(other)
        with self.assertRaises(ValueError):
            clear(confirmed=False)
        with patch.object(store, "index", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            clear()
        with store.db() as db:
            self.assertEqual([json.loads(r[0])["body"] for r in db.execute(
                "SELECT record FROM revisions WHERE note=? ORDER BY revision", (uid,))], ["初始内容", "更新内容"])
        self.assertTrue(clear()["cleared"])
        with self.assertRaises(PermissionError):
            clear()
        with store.db() as db:
            self.assertEqual(tuple(db.execute("SELECT body,title,status FROM notes WHERE id=?", (uid,)).fetchone()),
                             ("", "保留标题", "archived"))
            self.assertEqual(db.execute("SELECT body FROM notes WHERE id=?", (second,)).fetchone()[0], "保持不变")
            self.assertEqual([json.loads(r[0])["body"] for r in db.execute(
                "SELECT record FROM revisions WHERE note=?", (uid,))], ["", "", ""])
            for table in ("keywords", "indexdb.vectors"):
                self.assertFalse(db.execute("SELECT 1 FROM " + table + " WHERE id=?", (uid,)).fetchone())
        snapshots.export_json(store, root / "copy.json")
        self.assertNotIn("更新内容", (root / "copy.json").read_text())
