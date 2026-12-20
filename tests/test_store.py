"""Run using python -m unittest discover -s tests. No live profiles or model endpoints."""

import concurrent.futures
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from fastapi.testclient import TestClient

from adapters.bridge import Recall, handle
from adapters.codex_hook import run as codex_hook
from memory import Store
from ranking import feature_cache
from recall import app_for
from snapshots import backup, restore


class Stub:
    key = "fixture-vector"
    name = "test"
    dims = 12

    def encode(self, text):
        x = np.zeros(self.dims, dtype="<f4")
        for ch in text:
            x[ord(ch) % self.dims] += 1
        return x / max(1, np.linalg.norm(x))


class MemoryTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.tmp = Path(box.name)
        self.s = Store(self.tmp, Stub())
        self.owner = self.grant("A", "Studio", "studio", True)
        self.bob = self.grant("B", "Other", "write", True)
        self.reader = self.grant("A", "Viewer", "read")
        self.writer = self.grant("A", "Harness", "write", True)
        self.authorized = self.grant("A", "Team", "write", True, True)

    def grant(self, user, name, access, private=False, auto=False):
        return self.s.auth(self.s.issue(user, "project", name, access, private, auto))

    def put(self, c=None, **p):
        return self.s.save(c or self.owner, {"title": "标记", "body": "人工验证", "kind": "fact", **p})

    def test_scoped_search_read_and_links(self):
        a = self.put()
        public = self.put(scope="shared", related=[a["id"]])
        foreign = self.s.auth(self.s.issue("A", "wrong", "Cli", "read", True))
        for c in (self.bob, self.reader):
            with self.assertRaises(LookupError):
                self.s.read(c, a["id"])
            records = self.s.search(c, "标记")
            self.assertEqual([n["id"] for n in records], [public["id"]])
            self.assertFalse(records[0]["related"])
        self.assertFalse(self.s.search(foreign, "标记"))
        self.assertNotIn(a["id"], {i["id"] for i in self.s.search(self.reader, "标记")})
        self.assertEqual(len(self.s.search(self.writer, "标记")), 2)

    def test_title_index_upgrade_preserves_passages(self):
        self.put(body="分段正文" * 250)
        model = Stub()
        model.key = "chunks3-fixture"
        with self.s.db(True) as db:
            raw = db.execute("SELECT v FROM indexdb.vectors").fetchone()[0]
            db.execute(
                "UPDATE indexdb.vectors SET model=?,v=?", ("chunks2-fixture", raw[4 * model.dims :])
            )
        for _ in range(2):
            upgraded = Store(self.tmp, model)
            with upgraded.db() as db:
                row = db.execute("SELECT model,v FROM indexdb.vectors").fetchone()
                self.assertEqual(tuple(row), (model.key, raw))
            self.assertEqual(len(upgraded.search(self.writer, "分段正文")), 1)

    def test_feature_cache_retains_short_notes_and_evicts_by_size(self):
        features = feature_cache()
        first = features("0", "短文")
        oldest = features("2", "短文")
        for i in range(1, 4096):
            features(str(i), "短文")
        self.assertIs(first, features("0", "短文"))
        second = features("1", "短文")
        features("长", "文" * 2047)
        self.assertIs(first, features("0", "短文"))
        self.assertIs(second, features("1", "短文"))
        self.assertIsNot(oldest, features("2", "短文"))
        self.assertIsNot(features("长", "文" * 2048), features("长", "文" * 2048))

    def test_fresh_index_rebuild_edit_and_archive(self):
        note = self.put(body="旧正文")
        self.s.reindex(force=True)
        self.s.reindex(force=True)
        self.put(id=note["id"], revision=1, body="新正文")
        with self.s.db() as db:
            rows = db.execute("SELECT tokens FROM keywords").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIn("新正", rows[0][0])
            self.assertNotIn("旧正", rows[0][0])
            self.assertEqual(db.execute("SELECT rev FROM indexdb.vectors").fetchall()[0][0], 2)
        self.put(id=note["id"], revision=2, status="archived")
        with self.s.db() as db:
            self.assertIsNone(db.execute("SELECT id FROM keywords").fetchone())
            self.assertIsNone(db.execute("SELECT id FROM indexdb.vectors").fetchone())

    def test_first_revision_fast_path_does_not_skip_repair(self):
        note = self.put(body="首次写入")
        uid = note["id"]
        with self.s.db(True) as db:
            row = db.execute("SELECT * FROM notes WHERE id=?", (uid,)).fetchone()
            self.s.index(db, row)
            self.assertEqual(db.execute("SELECT count(*) FROM keywords").fetchone()[0], 1)
            db.execute("DELETE FROM indexdb.vectors WHERE id=?", (uid,))
            db.execute("UPDATE keywords SET tokens='过期关键词' WHERE id=?", (uid,))
        self.s.reindex()
        with self.s.db() as db:
            tokens, = db.execute("SELECT tokens FROM keywords WHERE id=?", (uid,)).fetchall()
            self.assertIn("首次", tokens[0])
            self.assertNotIn("过期", tokens[0])
            self.assertEqual(db.execute("SELECT rev FROM indexdb.vectors").fetchone()[0], 1)

    def test_first_revision_skips_fts_delete_but_reactivation_refreshes_content(self):
        statements = []
        original = self.s.index

        def trace(db, note, **kwargs):
            db.set_trace_callback(statements.append)
            return original(db, note, **kwargs)

        with patch.object(self.s, "index", side_effect=trace):
            note = self.put(status="draft")
            self.assertFalse(any("DELETE FROM keywords " in sql for sql in statements))
            self.put(id=note["id"], revision=1, body="采纳后文字")
            self.assertTrue(any("DELETE FROM keywords " in sql for sql in statements))
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM keywords").fetchone()[0], 1)
            self.assertIn("采纳", db.execute("SELECT tokens FROM keywords").fetchone()[0])
            self.assertEqual(db.execute("SELECT rev FROM indexdb.vectors").fetchone()[0], 2)

    def test_cached_view_observes_external_edits_and_archive(self):
        note = self.put(scope="shared")
        self.s.search(self.reader, "标记")
        view = self.s.vectors.snapshot
        self.s.search(self.reader, "标记")
        self.assertIs(view, self.s.vectors.snapshot)
        other = Store(self.tmp, Stub())
        other.save(
            self.owner, dict(id=note["id"], revision=1, title="更改", body="新正文", scope="shared")
        )
        result = self.s.search(self.reader, "更改")
        self.assertEqual(result[0]["body"], "新正文")
        self.assertIsNot(view, self.s.vectors.snapshot)
        other.save(
            self.owner,
            dict(id=note["id"], revision=2, title="更改", body="新正文", status="archived"),
        )
        self.assertEqual(self.s.search(self.reader, "更改"), [])

    def test_concurrent_search_keeps_permissions_and_audits(self):
        private = self.put()
        public = self.put(scope="shared")
        actors = [self.writer, self.reader, self.bob] * 8
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda actor: self.s.search(actor, "标记"), actors))
        for actor, hits in zip(actors, results):
            expected = {public["id"]}
            if actor == self.writer:
                expected.add(private["id"])
            self.assertEqual({n["id"] for n in hits}, expected)
            self.assertEqual(len(hits), len(expected))
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls").fetchone()[0], len(actors))

    def test_ingest_write_bounds(self):
        with self.assertRaises(PermissionError):
            self.put(self.reader)
        with self.assertRaises(PermissionError):
            self.put(self.writer, scope="shared")
        with self.assertRaises(ValueError):
            self.put(self.writer, body="密码：testing")
        with self.assertRaises(ValueError):
            self.put(self.writer, body="Bearer 123456789")
        with self.assertRaises(ValueError):
            self.put(self.writer, related=["bad"])
        with self.assertRaises(PermissionError):
            self.put(self.writer, id="no")

    def test_auto_share_is_grant_and_content_gated(self):
        p = dict(
            kind="experience", title="团队经验·备份", body="先恢复验证，再清理缓存。", scope="auto"
        )
        self.assertEqual(self.put(self.writer, **p)["scope"], "private")
        self.assertEqual(self.put(self.authorized, **p)["scope"], "shared")
        self.assertEqual(self.put(self.authorized, **dict(p, body="涉及个人住址"))["scope"], "private")
        self.assertEqual(self.put(self.authorized, **dict(p, kind="decision"))["scope"], "private")
        self.assertEqual(self.put(self.authorized, **dict(p, status="draft"))["scope"], "private")

    def test_retrieval_trace_is_scoped_and_never_stores_query_or_candidate_text(self):
        self.put()
        self.put(title="标记乙")
        other = self.grant("B", "Studio", "studio", True)
        self.put(other, title="标记丙")
        query = "标记"
        self.s.search(self.writer, query, 1)
        call = self.s.state(self.owner)["calls"][0]
        t = call["trace"]
        self.assertEqual((t["indexed"], t["lexical"], t["candidates"], t["ranked"]), (2, 2, 2, 1))
        self.assertEqual(t["returned"], len(call["hits"]))
        self.assertEqual(t["filtered"], 0)
        self.assertFalse(t["automatic"])
        self.assertTrue(all(isinstance(v, int) and v >= 0 for v in t.values()))
        self.assertGreaterEqual(t["total_us"], sum(v for k, v in t.items()
                                                if k.endswith("_us") and k != "total_us"))
        self.assertNotIn(query, json.dumps(call, ensure_ascii=False))
        self.assertFalse(self.s.state(other)["calls"])
        with self.s.db(True) as db:
            db.execute("DELETE FROM calls WHERE id=?", (call["id"],))
            self.assertFalse(db.execute("SELECT 1 FROM retrieval_traces").fetchone())
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?)",
                       ("legacy", "project", "A", "old", "2025-01-01", "digest", "[]"))
        self.assertNotIn("trace", self.s.state(self.owner)["calls"][0])

    def test_retrieval_trace_covers_empty_and_filtered_context(self):
        self.s.search(self.reader, "无候选")
        t = self.s.state(self.owner)["calls"][0]["trace"]
        self.assertEqual((t["indexed"], t["returned"]), (0, 0))
        self.put(title="标记", body="标记")
        # Force a lexical match with a weak vector, below the automatic threshold.
        with patch.object(self.s.encoder, "encode", return_value=np.zeros(Stub.dims, dtype="<f4")):
            self.assertEqual(self.s.context(self.writer, "标记")["items"], [])
        t = self.s.state(self.owner)["calls"][0]["trace"]
        self.assertTrue(t["automatic"])
        self.assertEqual((t["ranked"], t["filtered"], t["returned"]), (1, 1, 0))

    def test_revision_revoke_and_restore(self):
        shared = self.put(scope="shared")
        viewer = self.grant("B", "Studio", "studio", True)
        self.s.search(viewer, "标记")
        self.assertEqual(len(self.s.state(viewer)["calls"][0]["hits"]), 1)
        with self.assertRaises(PermissionError):
            self.put(viewer, id=shared["id"], revision=1)
        edited = self.put(id=shared["id"], revision=1, body="改为私有")
        self.assertEqual(edited["revision"], 2)
        with self.assertRaises(ValueError):
            self.put(id=shared["id"], revision=1)
        old = self.s.state(viewer)["calls"][0]
        self.assertFalse(old["hits"])
        self.assertEqual(old["trace"]["returned"], 1)
        self.assertNotIn(shared["id"], str(old))
        self.assertFalse(self.s.state(viewer)["notes"])
        self.assertFalse(self.s.search(self.reader, "标记"))
        restored = self.put(id=shared["id"], revision=2, restore=1)
        self.assertEqual(restored["body"], "人工验证")
        self.assertEqual(restored["scope"], "private")
        self.assertEqual(restored["status"], "draft")
        self.assertFalse(self.s.search(self.writer, "标记"))

    def test_conflict_and_archiving(self):
        original = self.put(self.writer)
        draft = self.put(self.writer, body="冲突内容")
        self.assertEqual(draft["status"], "draft")
        self.assertEqual([n["id"] for n in self.s.search(self.writer, "标记")], [original["id"]])
        self.put(id=original["id"], revision=1, status="archived")
        self.assertFalse(self.s.search(self.writer, "标记"))

    def test_idempotency_concurrent(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            calls = list(pool.map(lambda i: self.put(self.writer, event_id="same"), range(14)))
        self.assertEqual(len({n["id"] for n in calls}), 1)
        with self.assertRaises(ValueError):
            self.put(self.writer, event_id="same", body="不允许篡改")
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0], 1)

    def test_persistent_backup_and_index_rebuild(self):
        n = self.put(body="记忆备份恢复验证")
        backup(self.s, self.tmp / "snapshot")
        restore(self.tmp / "snapshot", self.tmp / "recovery", Stub())
        self.assertRaises(
            FileExistsError, restore, self.tmp / "snapshot", self.tmp / "recovery", Stub()
        )
        f = self.tmp / "snapshot/manifest.json"
        f.write_text(f.read_text().replace('"sha256": "', '"sha256": "x'))
        self.assertRaises(ValueError, restore, self.tmp / "snapshot", self.tmp / "failure", Stub())
        self.assertFalse((self.tmp / "failure").exists())
        recovered = Store(self.tmp / "recovery", Stub())
        with self.assertRaises(PermissionError):
            recovered.search(self.writer, "备份恢复")
        with self.assertRaises(PermissionError):
            recovered.read(self.writer, n["id"])
        with recovered.db() as db:
            self.assertEqual(db.execute("select count(*) from clients").fetchone()[0], 0)
            self.assertEqual(db.execute("pragma integrity_check").fetchone()[0], "ok")
        reader = recovered.auth(recovered.issue("A", "project", "New access", "read", True))
        self.assertEqual(recovered.search(reader, "备份恢复")[0]["id"], n["id"])
        recovered.reindex(True)
        self.assertEqual(recovered.read(reader, n["id"])["body"], "记忆备份恢复验证")

    def test_long_text_and_log_minimization(self):
        self.put(body="分段正文" * 250 + "唯一尾部关键词")
        self.assertTrue(self.s.search(self.writer, "尾部关键词")[0]["keyword"])
        with self.s.db() as db:
            self.assertGreater(
                db.execute("select length(v) from indexdb.vectors").fetchone()[0], 4 * Stub.dims
            )
            row = db.execute("select query,hits from calls").fetchone()
            self.assertNotIn("尾部关键词", str(tuple(row)))
        self.assertFalse(self.s.context(self.writer, "OK")["text"])

    def test_assist_requires_explicit_consent(self):
        from assist import Assistant

        a = Assistant("http://127.0.0.1:8765/fixture", "test", None)
        with (
            patch.object(Assistant, "config", return_value=a),
            patch.object(Assistant, "refine") as invoke,
            TestClient(app_for(self.s, 19741)) as http,
        ):
            h = {"authorization": "Bearer " + self.s.issue("A", "project", "Studio", "studio", True)}
            item = dict(text="记忆片段", host="127.0.0.1:8765", model="test", consent=False)
            for data in [
                item,
                dict(item, consent=True, model="other"),
                dict(item, consent=True, host="wrong"),
            ]:
                self.assertEqual(http.post("/v1/studio/refine", json=data, headers=h).status_code, 403)
            invoke.assert_not_called()
            invoke.return_value = {"title": "草稿"}
            self.assertEqual(
                http.post("/v1/studio/refine", json=dict(item, consent=True), headers=h).status_code,
                200,
            )
            invoke.assert_called_once_with("记忆片段")
            self.assertFalse(self.s.state(self.owner)["notes"])

    def test_auth_and_http_revocation(self):
        with TestClient(app_for(self.s, 19741)) as http:
            self.assertEqual(http.get("/v1/studio/state").status_code, 401)
            ticket = self.s.issue("A", "project", "Studio", "ticket", True, ttl=10)
            self.assertEqual(
                http.get("/v1/studio/state", headers={"authorization": "Bearer " + ticket}).status_code,
                403,
            )
            logged = http.post("/v1/login", json={"ticket": ticket})
            self.assertEqual(logged.status_code, 200)
            self.assertEqual(http.post("/v1/login", json={"ticket": ticket}).status_code, 403)
            h = {"authorization": "Bearer " + logged.json()["token"]}
            no = http.post("/v1/studio/clients", json={"client": "x", "access": "write"}, headers=h)
            self.assertEqual(no.status_code, 400)
            key = http.post("/v1/studio/clients", json={"client": "x"}, headers=h).json()["token"]
            ch = {"authorization": "Bearer " + key}
            self.assertEqual(http.get("/v1/studio/state", headers=ch).status_code, 403)
            self.assertEqual(
                http.post("/v1/memories", json={"title": "a", "body": "b"}, headers=ch).status_code, 403
            )
            self.assertEqual(http.get("/v1/capabilities", headers=ch).status_code, 200)
            self.assertEqual(
                http.post(
                    "/v1/memories", json={"title": "a", "body": "b", "project": "wrong"}, headers=h
                ).status_code,
                422,
            )
            self.assertEqual(
                http.get(
                    "/v1/capabilities", headers={**h, "origin": "https://example.com"}
                ).status_code,
                403,
            )
            clients = http.get("/v1/studio/state", headers=h).json()["clients"]
            uid = next(c["id"] for c in clients if c["client"] == "x")
            self.assertTrue(http.delete("/v1/studio/clients/" + uid, headers=h).json()["revoked"])
            self.assertEqual(http.get("/v1/capabilities", headers=ch).status_code, 403)
            self.assertEqual(http.post("/v1/studio/logout", json={}, headers=h).status_code, 200)
            self.assertEqual(http.get("/v1/studio/state", headers=h).status_code, 403)

    def config(self, **opts):
        path = self.tmp / "config.json"
        path.write_text(
            json.dumps(dict(url="http://127.0.0.1:19741", token="test", cwd=str(self.tmp)) | opts)
        )
        path.chmod(0o600)
        return path

    def test_clients_do_not_read_other_workspaces(self):
        p = self.config()
        with patch.object(Recall, "request", return_value={"text": "limited"}) as f:
            ev = {"hook_event_name": "UserPromptSubmit", "prompt": "今天工作", "cwd": str(self.tmp)}
            self.assertEqual(codex_hook(dict(ev, cwd="/"), p), {})
            self.assertEqual(codex_hook(dict(ev, agent_id="child"), p), {})
            self.assertEqual(codex_hook(dict(ev, prompt="密码:1"), p), {})
            f.assert_not_called()
            self.assertEqual(codex_hook(ev, p)["hookSpecificOutput"]["additionalContext"], "limited")

    def test_space_membership_and_revocation(self):
        import spaces

        owner = self.owner
        b = self.s.issue("B", "project", "Cli_B", "read", True)
        separate = self.s.issue("B", "private-space", "Cli_private", "read", True)
        with self.assertRaises(PermissionError):
            spaces.membership(self.s, dict(self.bob, access="studio"), "A", True)
        spaces.membership(self.s, owner, "B", True)
        with self.assertRaises(PermissionError):
            self.s.auth(b)
        self.assertEqual(self.s.auth(separate)["project"], "private-space")
        with self.assertRaises(PermissionError):
            spaces.switch(self.s, owner, "private-space", False)
        spaces.membership(self.s, owner, "B", False)
        new = self.s.auth(spaces.switch(self.s, owner, "additional", True)["token"])
        self.assertEqual(new["project"], "additional")
        self.assertEqual(set(spaces.info(self.s, new)["projects"]), {"project", "additional"})
        self.assertTrue(self.s.state(new)["notes"] == [])
        with self.assertRaises(ValueError):
            spaces.switch(self.s, new, "project", True)

    def test_capture_modes_and_queue(self):
        x = Recall(self.config())
        ev = dict(event="after_turn", role="user", text="记住：青枫项目已经验收")
        self.assertEqual(handle(x, ev)["status"], "ignored")
        x = Recall(self.config(capture="drafts", offline_queue=True))
        self.assertEqual(handle(x, dict(ev, role="assistant"))["status"], "ignored")
        self.assertEqual(handle(x, dict(ev, text="记住：密钥=测试"))["status"], "ignored")
        with patch.object(x, "request", side_effect=OSError()):
            for _ in range(2):
                self.assertEqual(handle(x, ev)["status"], "queued")
        y = Recall(self.config(capture="drafts", offline_queue=True, token="another"))
        self.assertEqual(y.flush(), 0)
        with patch.object(x, "request", return_value={"status": "draft"}) as f:
            self.assertEqual(x.flush(), 1)
            self.assertEqual(x.flush(), 0)
            handle(x, dict(ev, text="项目决定保存草稿。不要带入后面的内容。"))
            data = f.call_args.args[1]
            self.assertEqual(data["body"], "项目决定保存草稿")
            self.assertEqual(data["status"], "draft")
        self.assertEqual(x.cache.stat().st_mode & 0o077, 0)

    def test_client_rejects_insecure_config(self):
        p = self.config()
        p.chmod(0o644)
        with self.assertRaises(PermissionError):
            Recall(p)
        with self.assertRaises(ValueError):
            Recall(self.config(url="http://example.com"))


if __name__ == "__main__":
    unittest.main()
