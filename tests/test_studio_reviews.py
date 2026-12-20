from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import dossier
from memory import Store
from recall import app_for
from snapshots import backup, restore
from studio_reviews import Queue
from test_store import Stub
import test_web_portal


BASE = "/v1/studio/reviews"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.s = Store(self.root / "db", Stub())
        self.key = self.s.issue("a", "one", "Studio", "studio", True)
        self.admin = self.s.auth(self.key)
        self.writer_key = self.s.issue("a", "one", "bot", "write", True)
        self.writer = self.s.auth(self.writer_key)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.http = self.enterContext(TestClient(app_for(self.s, port)))
        self.http.headers["Authorization"] = "Bearer " + self.key
        self.meta = dict(topic="青枫", branch="main", stage="decided", evidence="会议 1")
        self.data = dict(title="服务", body="服务部署在甲主机", record=self.meta, session="run")
        self.old = self.s.save(self.admin, dict(self.data, record=dict(self.meta, certainty="confirmed")))
        self.incoming = dict(self.data, title="迁移", body="服务部署在乙主机", event_id="next")
        self.new = self.s.save(self.writer, self.incoming)
        self.replace = dict(id=self.new["id"], revision=1, action="replace",
                            target_id=self.old["id"], target_revision=1)

    def listing(self):
        response = self.http.get(BASE)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def post(self, data, status=200, route="resolve"):
        response = self.http.post(BASE + "/" + route, json=data)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def undo(self, receipt, status=200):
        return self.post(dict(receipt=receipt), status, "undo")

    def indexed(self, uid, revision):
        with self.s.db() as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT id,rev FROM indexdb.vectors")],
                             [(uid, revision)])
            self.assertEqual([r[0] for r in db.execute("SELECT id FROM keywords")], [uid])

    def test_replace_undo_history_version_and_event(self):
        before = self.s.state(self.admin)
        item, = self.listing()["items"]
        self.assertEqual(item["rule"], "conflict")
        match, = item["matches"]
        self.assertEqual(match["rule"], "property_conflict")
        self.assertEqual(match["note"]["id"], self.old["id"])
        self.assertEqual(item["candidate"]["origin"], self.s.read(self.admin, self.new["id"])["origin"])
        self.assertEqual(before, self.s.state(self.admin))
        receipt = self.post(self.replace)["receipt"]
        self.assertNotEqual(before["version"], self.s.state(self.admin)["version"])
        recent, = self.listing()["recent"]
        self.assertEqual(self.listing()["items"], [])
        for key, original in [("candidate", item["candidate"]), ("target", match["note"])]:
            self.assertEqual(recent[key]["revision"], 2)
            for field in original.keys() - {"revision", "updated", "status"}:
                self.assertEqual(recent[key][field], original[field])
        self.assertEqual(recent["candidate"]["record"]["certainty"], "reported")
        self.assertEqual(recent["target"]["status"], "archived")
        self.assertEqual(self.s.save(self.writer, self.incoming)["status"], "active")
        self.indexed(self.new["id"], 2)
        self.post(self.replace, 409)
        self.assertEqual(self.undo(receipt), dict(version=1, undone=True))
        self.undo(receipt, 409)
        self.indexed(self.old["id"], 3)
        self.assertEqual(self.listing()["recent"], [])
        self.assertEqual(self.s.save(self.writer, self.incoming)["status"], "draft")
        self.assertEqual(dossier.current(self.s, self.admin)["items"][0]["record"]["certainty"],
                         "confirmed")
        with self.s.db() as db:
            for table in ("revisions", "project_records"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 6)

    def test_scoped_queue_and_decisions(self):
        self.s.save(self.admin, dict(title="普通", body="普通", status="draft"))
        for patch_meta in [dict(topic="另一"), dict(branch="other")]:
            self.s.save(self.admin, dict(self.data, record=dict(self.meta, **patch_meta)))
        self.assertEqual(len(self.listing()["items"]), 1)
        candidate = dict(id=self.new["id"], revision=1)
        self.post(dict(candidate, action="accept"), 409)
        self.post(dict(candidate, action="replace"), 422)
        self.post(dict(self.replace, action="keep"), 422)
        self.post(dict(self.replace, revision=True), 422)
        self.post(dict(self.replace, target_revision=2), 409)
        self.post(dict(self.replace, target_id=self.new["id"]), 409)
        copy = self.s.save(self.writer, dict(self.data, title="别名"))
        self.post(dict(self.replace, id=copy["id"]), 409)
        keep = self.post(dict(id=copy["id"], revision=1, action="keep"))
        recent, = self.listing()["recent"]
        self.assertIsNone(recent["target"])
        self.assertEqual(recent["candidate"]["status"], "archived")
        self.undo(keep["receipt"])
        self.s.save(self.admin, dict(self.data, body="服务部署在丙主机"))
        self.post(self.replace, 409)
        self.assertEqual(self.s.read(self.admin, self.old["id"])["revision"], 1)

    def test_clear_stale_and_later_edits(self):
        clear = self.s.save(self.admin, dict(self.data, title="独立", body="新条目", status="draft"))
        command = dict(id=clear["id"], revision=1, action="accept")
        self.assertIn("clear", [i["rule"] for i in self.listing()["items"]])
        self.undo(self.post(command)["receipt"])
        self.post(command, 409)
        self.s.save(self.admin, dict(self.data, title="独立", body="新条目"))
        self.post(dict(command, revision=3), 409)
        receipt = self.post(self.replace)["receipt"]
        self.s.save(self.admin, dict(self.data, id=self.old["id"], revision=2,
                                     body="后续人工更改", status="archived"))
        self.assertFalse(self.listing()["recent"])
        self.undo(receipt, 409)
        self.assertEqual(self.s.read(self.admin, self.old["id"])["body"], "后续人工更改")
        self.assertEqual(self.s.read(self.admin, self.new["id"])["status"], "active")

    def test_undo_checks_fresh_conflicts(self):
        receipt = self.post(self.replace)["receipt"]
        self.s.save(self.admin, dict(self.data, title="新增"))
        self.assertFalse(self.listing()["recent"])
        self.undo(receipt, 409)

    def test_permission_and_revocation(self):
        receipt = self.post(self.replace)["receipt"]
        for user, project in [("b", "one"), ("a", "two")]:
            key = self.s.issue(user, project, "Studio", "studio", True)
            self.http.headers["Authorization"] = "Bearer " + key
            self.assertEqual(self.listing(), dict(version=1, items=[], recent=[]))
            self.undo(receipt, 409)
            self.post(self.replace, 409)
        for key in (self.writer_key, self.s.issue("a", "one", "Blind", "studio", False)):
            self.http.headers["Authorization"] = "Bearer " + key
            self.assertEqual(self.http.get(BASE).status_code, 403)
            self.undo(receipt, 403)
        self.http.headers["Authorization"] = "Bearer " + self.key
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.admin["id"],))
        self.undo(receipt, 403)
        with self.s.db(True) as db, self.assertRaises(PermissionError):
            Queue(self.s, db, self.admin)

    def test_expiry_and_foreign_candidate(self):
        for user, project in [("other", "one"), ("a", "two")]:
            key = self.s.issue(user, project, "Studio", "studio", True)
            self.http.headers["Authorization"] = "Bearer " + key
            self.post(dict(id=self.new["id"], revision=1, action="keep"), 409)
        self.http.headers["Authorization"] = "Bearer " + self.key
        with self.s.db(True) as db:
            db.execute("UPDATE clients SET expires=1 WHERE id=?", (self.admin["id"],))
        self.post(self.replace, 403)
        with self.s.db(True) as db, self.assertRaises(PermissionError):
            Queue(self.s, db, self.admin)
        self.indexed(self.old["id"], 1)

    def test_edited_candidate_cannot_be_reverted(self):
        receipt = self.post(self.replace)["receipt"]
        self.s.save(self.admin, dict(id=self.new["id"], revision=2, title="已编辑",
                                     body="不再属于项目档案", scope="shared"))
        self.assertEqual(self.listing()["recent"], [])
        self.undo(receipt, 409)
        self.assertEqual(self.s.read(self.admin, self.new["id"])["scope"], "shared")
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM review_receipts").fetchone()[0], 0)

    def test_concurrent_and_atomic(self):
        before = self.s.state(self.admin)
        with patch.object(self.s.encoder, "encode", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.post(self.replace)
        self.assertEqual(self.s.state(self.admin), before)
        self.indexed(self.old["id"], 1)
        self.assertFalse(self.listing()["recent"])
        with ThreadPoolExecutor(3) as pool:
            for path in ("resolve", "undo"):
                payload = self.replace if path == "resolve" else dict(receipt=receipt)
                responses = list(pool.map(
                    lambda _: self.http.post(BASE + "/" + path, json=payload), range(3)
                ))
                self.assertEqual(sorted(r.status_code for r in responses), [200, 409, 409])
                if path == "resolve":
                    receipt = self.listing()["recent"][0]["receipt"]
                    with patch.object(self.s.encoder, "encode", side_effect=RuntimeError):
                        with self.assertRaises(RuntimeError):
                            self.undo(receipt)
                    self.indexed(self.new["id"], 2)
        self.indexed(self.old["id"], 3)

    def test_snapshots_old_and_new(self):
        with self.s.db(True) as db:
            db.execute("DROP TRIGGER expire_review")
            db.execute("DROP TABLE review_receipts")
        backup(self.s, self.root / "legacy")
        restore(self.root / "legacy", self.root / "old", Stub())
        self.s = Store(self.root / "db", Stub())
        receipt = self.post(self.replace)["receipt"]
        info = backup(self.s, self.root / "snapshot")
        self.assertEqual(info["counts"]["review_receipts"], 1)
        restore(self.root / "snapshot", self.root / "restored", Stub())
        restored = Store(self.root / "restored", Stub())
        with self.assertRaises(PermissionError):
            restored.auth(self.key)
        admin = restored.auth(restored.issue("a", "one", "Fresh", "studio", True))
        with restored.db(True) as db:
            Queue(restored, db, admin).undo(receipt)
        self.assertEqual(dossier.current(restored, admin)["items"][0]["id"], self.old["id"])

    def test_recent_limit_and_order(self):
        receipts = []
        for i in range(21):
            n = self.s.save(self.admin, dict(self.data, title=str(i), status="draft"))
            receipts.append(self.post(dict(id=n["id"], revision=1, action="keep"))["receipt"])
        self.assertEqual([r["receipt"] for r in self.listing()["recent"]], receipts[::-1][:20])

    def test_batch_matches_full_scan_and_single_preview(self):
        import review

        # Force title, body and attribute matches to overlap, with unrelated
        # groups holding exactly the same facts. Include an empty branch.
        for topic, branch in (("青枫", "main"), ("青枫", ""), ("赤枫", "main")):
            for status, title, body, stage in (
                ("active", "参数", "API 端口为8080。服务部署在甲主机", "decided"),
                ("active", "参数", "第二种取值", "decided"),
                ("active", "演练", "API 端口为9090", "tested"),
                ("draft", "新配置", "ＡＰＩ  端口为８０８０。服务部署在甲主机", "decided"),
                ("draft", "参数", "API 端口为8888。服务已改到乙主机", "decided"),
                ("draft", "演练", "API 端口为9090", "proposed"),
                ("draft", "其它", "不相关", "tested"),
            ):
                meta = dict(self.meta, topic=topic, branch=branch, stage=stage)
                self.s.save(self.admin, dict(title=title, body=body, status=status, record=meta))

        with self.s.db() as db:
            db.execute("BEGIN")
            queue = Queue(self.s, db, self.admin)
            data = queue.listing()
            self.assertEqual(len(data["items"]), 13)
            self.assertEqual(len(queue.indexes), 3)
            for item in data["items"]:
                note = item["candidate"]
                fields = (db, self.writer, note["title"], note["body"], note["kind"],
                          note["record"], "draft")
                baseline = review.preview(*fields, active=dossier.rows(db, self.writer, True))
                self.assertEqual(review.preview(*fields), baseline)
                refs = [dict(id=m["note"]["id"], revision=m["note"]["revision"],
                             reason=m["reason"], rule=m["rule"]) for m in item["matches"]]
                self.assertEqual(refs, baseline["matches"])
                self.assertEqual(item["rule"], baseline["rule"] if refs else "clear")


class WebReviewTests(unittest.TestCase):
    def test_cookie_session_and_routes(self):
        portal = test_web_portal.WebTests()
        self.addCleanup(portal.doCleanups)
        portal.setUp()
        get = lambda: portal.http.get("/studio/reviews", headers=portal.headers)
        self.assertEqual(get().status_code, 401)
        portal.login()
        n = portal.post("memories", dict(title="方案", body="建议", status="draft",
                                        record=dict(topic="测试"))).json()
        self.assertEqual(get().json()["items"][0]["candidate"]["id"], n["id"])
        result = portal.post("reviews/resolve", dict(id=n["id"], revision=1, action="accept"))
        self.assertEqual(portal.post("reviews/undo", dict(receipt=result.json()["receipt"])).status_code, 200)
        self.assertEqual(portal.post("reviews/other", {}).status_code, 404)
        self.assertEqual(portal.post("reviews", {}).status_code, 404)
        for suffix in ("resolve", "undo"):
            path = "/studio/reviews/" + suffix
            self.assertEqual(portal.http.get(path, headers=portal.headers).status_code, 404)
            self.assertEqual(portal.post("reviews/" + suffix + "/", {}).status_code, 404)
