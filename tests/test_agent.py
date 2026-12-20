"""Use synthetic notes only. No external models or live profiles."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import agent_tools
from assist import Assistant
from memory import Store, new_id
from recall import app_for
from snapshots import backup, restore
from test_store import Stub


URL = "/v1/studio/agent"
MODEL = Assistant("https://agent.invalid/v1/chat/completions", agent_tools.ASTRA, None)
USAGE = {"total_tokens": 172}
SYNTHETIC = {
    "proposals": [
        dict(
            title="青枫计划",
            body="计划周五再做核验，尚未发布。",
            kind="event",
            evidence=[dict(source=1, quote="周五再核验")],
        )
    ]
}


def selected(*notes):
    return [dict(id=n["id"], revision=n["revision"]) for n in notes]


def until(fn, limit=5):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(0.03)
    raise AssertionError("Timed out waiting for agent")


class AgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = Store(self.root / "db", Stub())
        self.key = self.s.issue("Alice", "A", "Studio", "studio", True)
        self.c = self.s.auth(self.key)
        self.b = self.s.auth(self.s.issue("Bob", "A", "Studio", "studio", True))
        self.writer = self.s.issue("Alice", "A", "Codex", "write", True)
        self.w = self.s.auth(self.writer)
        with patch.object(Assistant, "config", return_value=MODEL):
            self.app = app_for(self.s, 19741)
        self.http = self.enterContext(TestClient(self.app))
        self.http.headers["Authorization"] = "Bearer " + self.key

    def post(self, op, status=200, **data):
        response = self.http.post(URL, json=dict(op=op, **data))
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def note(self, body="青枫计划周五再核验。", title="青枫", actor=None, **opts):
        return self.s.save(actor or self.c, dict(title=title, body=body, **opts))

    def run_job(self, *notes, model=False, **extra):
        data = dict(notes=selected(*notes), **extra)
        if model:
            preview = self.post("preview", **data)
            data.update(mode="astra", consent=True, fingerprint=preview["fingerprint"])
        return self.post("run", request_id=new_id(), **data)["id"]

    def wait(self, job, want="ready"):
        def fetch():
            obj = self.post("get", id=job)
            return obj if obj["state"] not in ("queued", "checking", "thinking", "verifying") else None

        result = until(fetch)
        self.assertEqual(result["state"], want, result)
        return result

    def test_local_duplicate_undo_and_read_only_active(self):
        old = self.note()
        client_note = self.note(actor=self.w, status="draft")
        conflict = self.note("青枫计划本周暂停。", actor=self.w, status="draft")
        task = self.run_job(client_note, conflict)
        found = self.wait(task)["findings"]
        self.assertEqual([f["rule"] for f in found], ["duplicate", "conflict"])
        self.assertEqual(found[0]["target"]["id"], old["id"])
        self.post("apply", 409, id=task, slot=1)
        self.post("apply", 409, id=task, slot=2)
        result = self.post("apply", id=task, slot=0)
        self.assertTrue(result["changes"][0]["can_undo"])
        self.assertEqual(self.s.read(self.c, client_note["id"])["status"], "archived")
        self.assertEqual(self.s.read(self.c, old["id"])["revision"], 1)
        self.post("apply", 409, id=task, slot=0)
        undo = self.post("undo", id=task, slot=0)
        self.assertFalse(undo["changes"][0]["can_undo"])
        self.assertEqual(self.s.read(self.c, client_note["id"])["status"], "draft")
        self.assertEqual(self.s.read(self.c, client_note["id"])["revision"], 3)
        self.post("undo", 409, id=task, slot=0)

    def test_multiple_local_proposals_and_no_automatic_writes(self):
        raw = self.note("偏好：输出先给结论。决定：本周只做测试。")
        out = self.wait(self.run_job(raw))
        self.assertEqual([f["proposal"]["kind"] for f in out["findings"]], ["preference", "decision"])
        self.assertEqual(len(self.s.state(self.c)["notes"]), 1)
        more = self.wait(self.run_job(raw, goal="preferences"))
        self.assertEqual(len(more["findings"]), 1)
        draft = self.post("apply", id=out["id"], slot=0)["changes"][0]["note"]
        created = self.s.read(self.c, draft)
        self.assertEqual(
            (created["client"], created["scope"], created["status"]),
            ("Recall Agent", "private", "draft"),
        )
        self.post("apply", 409, id=more["id"], slot=0)
        self.note("有所修订", id=draft, revision=1, status="draft")
        self.post("undo", 409, id=out["id"], slot=0)
        self.assertEqual(self.s.read(self.c, draft)["body"], "有所修订")

    def test_race_atomicity(self):
        raw = self.note("偏好：一页呈现。决定：仅本人可见。")
        job = self.run_job(raw)
        self.wait(job)
        with patch.object(self.s, "index", side_effect=ValueError("rollback")):
            self.post("apply", 400, id=job, slot=0)
        self.assertFalse(self.post("get", id=job)["changes"])

        def action(_):
            return self.http.post(URL, json=dict(op="apply", id=job, slot=0)).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(action, range(2))), [200, 409])
        changes = self.post("undo", id=job, slot=0)["changes"]
        self.assertEqual(self.s.read(self.c, changes[0]["note"])["status"], "archived")
        self.assertEqual(len(self.s.state(self.c)["notes"]), 2)

    def test_scope_and_stale_results(self):
        self.note("其他成员私有", actor=self.b)
        shared = self.note("有权阅读的共享", actor=self.b, scope="shared")
        own_shared = self.note("我的共享", scope="shared")
        note = self.note()
        with self.assertRaisesRegex(ValueError, "凭据"):
            self.note("password: clearly-not-a-real-secret")
        for n in (shared, own_shared):
            self.post("run", 409, request_id=new_id(), notes=selected(n))
        job = self.run_job(note)
        self.assertFalse(self.wait(job)["findings"])
        self.note("改到下周", id=note["id"], revision=1)
        stale = self.post("get", id=job)
        self.assertEqual(stale["state"], "stale")
        self.assertNotIn("notes", stale)
        self.assertNotIn(note["body"], str(stale))
        for key in (self.writer, self.s.issue("Alice", "A", "Studio", "studio", False)):
            self.http.headers["Authorization"] = "Bearer " + key
            self.post("list", 403)
            self.post("get", 403, id=job)
        for member, space in (("Alice", "B"), ("Bob", "A")):
            self.http.headers["Authorization"] = "Bearer " + self.s.issue(
                member, space, "Studio", "studio", True
            )
            self.post("get", 404, id=job)
            self.post("undo", 404, id=job, slot=0)
            self.assertEqual(self.post("list")["items"], [])

    def test_duplicate_target_mutated(self):
        old = self.note()
        new = self.note(status="draft")
        job = self.run_job(new)
        self.wait(job)
        self.note("新事实", id=old["id"], revision=1)
        self.assertNotIn("findings", self.wait(job, "stale"))
        self.post("apply", 409, id=job, slot=0)

    def test_trigger_is_opt_in_local_scoped_and_snapshot_does_not_rearm(self):
        first = self.note(actor=self.w, status="draft")
        self.assertFalse(self.post("list")["watch"])
        with patch.object(Assistant, "complete", side_effect=AssertionError) as call:
            self.post("watch", enabled=True)
            self.note()
            self.note(actor=self.b, status="draft")
            self.note(body="更新", id=first["id"], revision=1, status="draft")
            self.assertFalse(self.post("list")["items"])
            second = self.note(actor=self.w, status="draft")
            jobs = self.post("list")["items"]
            self.assertEqual(len(jobs), 1)
            self.assertEqual(jobs[0]["mode"], "watch")
            out = self.wait(jobs[0]["id"])
            self.assertEqual(out["notes"][0]["id"], second["id"])
            call.assert_not_called()
        backup(self.s, self.root / "copy")
        restore(self.root / "copy", self.root / "restored", Stub())
        copied = Store(self.root / "restored", Stub())
        with copied.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_watch").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM agent_jobs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM clients").fetchone()[0], 0)
        self.post("watch", enabled=False)
        self.note(status="draft")
        self.assertEqual(len(self.post("list")["items"]), 1)

    def test_preview_consent_and_exact_outbound(self):
        raw = self.note()
        self.note("另一条不能发送的测试内容", "青枫补充")
        sel = selected(raw)
        preview = self.post("preview", notes=sel)
        self.assertEqual(
            json.loads(preview["text"]), [dict(source=1, title=raw["title"], body=raw["body"])]
        )
        self.assertEqual(preview["model"], agent_tools.ASTRA)
        data = dict(notes=sel, mode="astra", request_id=new_id(), fingerprint=preview["fingerprint"])
        with patch.object(Assistant, "complete", return_value=(SYNTHETIC, USAGE)) as call:
            self.post("run", 403, **data)
            self.post("run", 403, **data, goal="progress", consent=True)
            self.post("run", 422, **data, owner="other")
            call.assert_not_called()
            job = self.post("run", **data, consent=True)["id"]
            result = self.wait(job)
            self.assertEqual(result["usage"], USAGE)
            self.assertEqual(self.post("run", **data, consent=True)["id"], job)
            self.post("run", 400, notes=sel, request_id=data["request_id"])
            call.assert_called_once_with(preview["system"], preview["text"], agent=True)
        self.assertEqual(len(self.s.state(self.c)["notes"]), 2)
        with self.assertRaisesRegex(ValueError, "Astra"):
            agent_tools.model_input([raw], "organize", None)

    def test_invalid_model_response_and_private_patterns(self):
        for body in (
            "查证 person@example.org",
            "转到 192.168.2.1",
            "/Users/example/file",
            "项目主页 https://example.test",
            "联系 13800138000",
            "长" * 2100,
        ):
            n = self.note(body)
            self.post("preview", 400, notes=selected(n))
        raw = self.note()
        p = SYNTHETIC["proposals"][0]
        for obj in (
            {"proposals": [dict(p, scope="shared")]},
            {"proposals": [dict(p, evidence=[])]},
            {"proposals": [dict(p, evidence=[dict(source=1, quote="已上线")])]},
            {"proposals": [dict(p, evidence=[dict(source=2, quote="周五再核验")])]},
            {"proposals": [dict(p, body="password: fictitious-example")]},
        ):
            with patch.object(Assistant, "complete", return_value=(obj, USAGE)):
                out = self.wait(self.run_job(raw, model=True), "failed")
                self.assertNotIn("findings", out)
                self.assertEqual(out["error"], "invalid")
        with patch.object(
            Assistant, "complete", side_effect=ValueError("simulated unauthorized response")
        ):
            self.assertEqual(self.wait(self.run_job(raw, model=True), "failed")["error"], "model")

    def test_cancel_and_revoke_inflight_cloud(self):
        entered, resume = Event(), Event()

        def block(*args, **kw):
            entered.set()
            resume.wait(5)
            return SYNTHETIC, USAGE

        n = self.note()
        with patch.object(Assistant, "complete", side_effect=block) as call:
            first = self.run_job(n, model=True)
            try:
                self.assertTrue(entered.wait(3))
                second = self.run_job(n, model=True)
                self.post("cancel", id=first)
                self.post("cancel", id=second)
                self.wait(self.run_job(n))  # independent local worker
            finally:
                resume.set()
            self.wait(first, "cancelled")
            self.wait(second, "cancelled")
            self.assertEqual(call.call_count, 1)
            entered.clear()
            resume.clear()
            try:
                last = self.run_job(n, model=True)
                self.assertTrue(entered.wait(3))
                with self.s.db(True) as db:
                    db.execute("DELETE FROM clients WHERE id=?", (self.c["id"],))
                self.http.headers["Authorization"] = "Bearer " + self.s.issue(
                    "Alice", "A", "Studio", "studio", True
                )
            finally:
                resume.set()
            self.assertNotIn("findings", self.wait(last, "stale"))
