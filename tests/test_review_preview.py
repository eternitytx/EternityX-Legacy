import socket
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

import dossier
from memory import Store
from recall import app_for
from test_store import Stub


class ReviewPreview(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(root.name, Stub())
        self.key = self.store.issue("a", "work", "writer", "write", True)
        self.user = self.store.auth(self.key)
        self.admin = self.store.auth(self.store.issue("a", "work", "Studio", "studio", True))
        self.meta = dict(topic="青枫", branch="main", stage="decided", evidence="会议一")
        self.note = dict(title="端口", body="API 端口为8080", record=self.meta, event_id="first")
        self.old = self.store.save(self.user, self.note)
        self.copy = dict(self.note, title="接入", body="ＡＰＩ  \n端口为８０８０", event_id="copy")
        self.change = dict(self.copy, body="API 端口改为8090", event_id="changed")

    def test_http_read_only_and_replay(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with TestClient(app_for(self.store, port)) as client:
            client.headers["Authorization"] = "Bearer " + self.key
            before = self.store.state(self.admin)
            preview = client.post("/v1/classify", json=self.copy).json()
            self.assertEqual(before, self.store.state(self.admin))
            self.assertEqual(preview["rule"], "duplicate")
            self.assertEqual(len(preview["matches"]), 1)
            ref = preview["matches"][0]
            self.assertEqual(set(ref), {"id", "revision", "rule", "reason"})
            self.assertEqual((ref["id"], ref["revision"]), (self.old["id"], 1))
            saved = client.post("/v1/memories", json=self.copy).json()
            self.assertEqual(saved["review"], preview)
            self.assertEqual((saved["scope"], saved["status"]), ("private", "draft"))
            for data, expected in [(self.note, self.old), (self.copy, saved)]:
                replay = client.post("/v1/classify", json=data).json()
                self.assertEqual((replay["rule"], replay["status"]), ("replay", expected["status"]))
                again = client.post("/v1/memories", json=data).json()
                self.assertEqual(again["review"], replay)
                self.assertEqual(again["id"], expected["id"])
                for path in ("/v1/classify", "/v1/memories"):
                    self.assertEqual(client.post(path, json=dict(data, body="改稿")).status_code, 400)
            self.assertEqual(len(self.store.state(self.admin)["notes"]), 2)

    def test_revision_withdrawal_and_draft_replay(self):
        edit = dict(self.note, id=self.old["id"], revision=1, body="API 端口为8081")
        self.store.save(self.admin, edit)
        draft = self.store.save(self.user, self.change)
        verdict = draft["review"]
        self.assertEqual(verdict["rule"], "conflict")
        ref, = verdict["matches"]
        self.assertEqual((ref["rule"], ref["revision"]), ("property_conflict", 2))
        self.assertIn("端口", ref["reason"])
        self.store.save(self.admin, dict(edit, revision=2, status="archived"))
        replay = self.store.save(self.user, self.change)
        self.assertEqual((replay["id"], replay["status"]), (draft["id"], "draft"))
        self.assertEqual(replay["review"]["matches"], [])
        self.assertEqual(dossier.current(self.store, self.user)["items"], [])
        fresh = self.store.save(self.user, dict(self.change, event_id="fresh"))
        self.assertEqual(fresh["status"], "active")
        self.assertEqual(fresh["review"]["matches"], [])

    def test_scope_and_stage_even_with_same_title(self):
        for user, space in [("a", "elsewhere"), ("b", "work")]:
            actor = self.store.auth(self.store.issue(user, space, "writer", "write", True))
            for data in (self.note, dict(self.change, title=self.note["title"])):
                self.assertEqual(self.store.classify(actor, data)["matches"], [])
        for patch in [dict(topic="红枫"), dict(branch="dev"), dict(branch="")]:
            for data in (self.copy, self.change):
                candidate = dict(data, title=self.note["title"], record=dict(self.meta, **patch))
                self.assertEqual(self.store.classify(self.user, candidate)["status"], "active")
        for stage in ("implemented", "tested", "released", "accepted"):
            data = dict(self.note, record=dict(self.meta, stage=stage), event_id=stage)
            self.assertEqual(self.store.save(self.user, data)["status"], "active")
        self.assertEqual(len(dossier.current(self.store, self.user)["items"]), 5)

    def test_no_legacy_or_shared_references(self):
        plain = dict(title="示例", body="旧笔记")
        self.assertNotIn("review", self.store.save(self.user, plain))
        other = self.store.auth(self.store.issue("b", "work", "Studio", "studio", True))
        self.store.save(other, dict(plain, scope="shared"))
        new = dict(plain, body="新内容")
        self.assertNotIn("matches", self.store.classify(self.user, new))
        self.assertEqual(self.store.save(self.user, new)["status"], "draft")
        data = dict(new, record=self.meta)
        self.assertEqual(self.store.save(self.user, data)["status"], "active")
        changed = dict(data, body="另一内容")
        match, = self.store.classify(self.user, changed)["matches"]
        self.assertEqual(match["rule"], "title_conflict")
        limited = self.store.auth(self.store.issue("a", "work", "limited", "read", False))
        for method in (self.store.classify, self.store.save):
            with self.assertRaises(PermissionError):
                method(limited, self.copy)

    def test_concurrent_new_events_and_replays(self):
        data = dict(self.note, body="构建产物保留七天", title="保留")
        other = dict(data, title="期限", event_id="b")
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda p: self.store.save(self.user, p),
                                    [dict(data, event_id="a"), other] * 3))
        self.assertEqual(len({n["id"] for n in results}), 2)
        self.assertEqual(sorted(n["status"] for n in results), ["active"] * 3 + ["draft"] * 3)

    def test_save_rechecks_and_never_persists_stale_references(self):
        first = self.store.classify(self.user, self.copy)
        self.assertEqual(first["rule"], "duplicate")
        self.store.save(self.admin, dict(id=self.old["id"], revision=1, title="端口", body="已撤回"))
        saved = self.store.save(self.user, self.copy)
        self.assertEqual(saved["status"], "active")
        self.assertEqual(saved["review"]["matches"], [])
        self.assertNotIn("review", self.store.read(self.user, saved["id"]))
        self.assertEqual(self.store.read(self.user, self.old["id"])["revision"], 2)
