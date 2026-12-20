import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import dossier
from memory import Store
from recall import app_for
from snapshots import backup, restore
from test_store import Stub


class DossierTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "db", Stub())
        self.key = self.store.issue("alice", "one", "Hermes", "write", True)
        self.writer = self.store.auth(self.key)
        self.admin = self.store.auth(self.store.issue("alice", "one", "Studio", "studio", True))
        self.data = dict(
            title="验收",
            body="完成测试",
            kind="event",
            event_id="run-1",
            record=dict(topic="青枫", stage="tested", evidence="测试 1"),
        )

    def test_api_identity_and_idempotency(self):
        with TestClient(app_for(self.store, 19741)) as client:
            self.assertEqual(client.get("/v1/dossier").status_code, 401)
            client.headers["Authorization"] = "Bearer " + self.key
            for _ in range(2):
                self.assertEqual(client.post("/v1/memories", json=self.data).status_code, 200)
            self.assertEqual(client.get("/v1/studio/dossier").status_code, 403)
            rows = client.get("/v1/dossier").json()["items"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["record"]["certainty"], "reported")
            self.assertNotIn("origin", rows[0])
            self.assertNotIn("idem", rows[0])
            changed = dict(self.data, record=dict(self.data["record"], stage="released"))
            self.assertEqual(client.post("/v1/memories", json=changed).status_code, 400)
            for user, space, private in [
                ("bob", "one", True),
                ("alice", "two", True),
                ("alice", "one", False),
            ]:
                key = self.store.issue(user, space, "Codex", "read", private)
                client.headers["Authorization"] = "Bearer " + key
                self.assertEqual(client.get("/v1/dossier").json()["items"], [])

    def test_rejected_metadata_and_atomicity(self):
        for invalid in [
            dict(topic=" "),
            dict(topic="abc", stage="released"),
            dict(topic="abc", stage="wrong"),
            dict(topic="abc", owner="bob"),
            dict(topic="docs", evidence="password: invalid-demo"),
        ]:
            with self.assertRaises(ValueError):
                self.store.save(self.writer, dict(self.data, record=invalid))
        with self.assertRaises(PermissionError):
            self.store.save(
                self.writer,
                dict(self.data, record=dict(self.data["record"], certainty="confirmed")),
            )
        with self.assertRaises(PermissionError):
            self.store.save(self.admin, dict(self.data, scope="shared"))
        with patch.object(self.store, "index", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.store.save(self.writer, self.data)
        self.assertFalse(self.store.state(self.admin)["notes"])
        self.assertFalse(dossier.current(self.store, self.writer)["items"])

    def test_restore_never_carries_confirmation(self):
        n = self.store.save(
            self.admin, dict(self.data, record=dict(self.data["record"], certainty="confirmed"))
        )
        self.store.save(self.admin, dict(id=n["id"], revision=1, title="改稿", body="暂缓"))
        self.assertFalse(dossier.current(self.store, self.writer)["items"])
        self.store.save(self.admin, dict(id=n["id"], revision=2, restore=1))
        row = self.store.state(self.admin)["notes"][0]
        self.assertEqual(row["record"]["certainty"], "reported")
        self.assertEqual(row["status"], "draft")
        self.assertFalse(dossier.current(self.store, self.writer)["items"])

    def test_snapshot_and_legacy(self):
        self.store.save(self.writer, dict(title="旧记录", body="旧内容"))
        with self.store.db(True) as db:
            db.execute("DROP TABLE project_records")
        self.store = Store(self.root / "db", Stub())
        self.assertFalse(dossier.current(self.store, self.writer)["items"])
        self.store.save(self.writer, self.data)
        meta = backup(self.store, self.root / "backup")
        self.assertEqual(meta["counts"]["project_records"], 1)
        restore(self.root / "backup", self.root / "restore", Stub())
        other = Store(self.root / "restore", Stub())
        actor = other.auth(other.issue("alice", "one", "Codex", "read", True))
        self.assertEqual(dossier.current(self.store, self.writer), dossier.current(other, actor))
