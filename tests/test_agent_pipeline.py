"""Exercise the Studio and service boundary with isolated fixtures, without any real key."""

from datetime import datetime
import json
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_config import ASTRA_URL, FLASH_URL
import agent_models as models
import agent_plans as plans
import agent_policy as policy
import agent_queue
import agent_tools as tools
from assist import Assistant
from memory import Store, new_id
from recall import app_for
import test_agent
from test_agent_lookup import Encoder, record
from test_store import Stub
import test_web_portal

PROVIDERS = {
    "flash": Assistant(FLASH_URL, tools.FLASH, "recall-key://" + "1" * 32),
    "astra": Assistant(ASTRA_URL, tools.ASTRA, "recall-key://" + "2" * 32),
}
USAGE = dict(input_tokens=140, output_tokens=40, total_tokens=180)
TEXT = "会议记录。决定：每周五复核样本。"
QUOTE = "决定：每周五复核样本。"


def reply(provider, body=QUOTE):
    return models.Reply(
        dict(
            proposals=[
                dict(
                    title="样本复核", body=body, kind="decision", evidence=[dict(source=1, quote=QUOTE)]
                )
            ]
        ),
        USAGE,
        models.VERSIONS[provider][-1],
    )


class Pipeline(unittest.TestCase):
    post = test_agent.AgentTests.post
    note = test_agent.AgentTests.note
    wait = test_agent.AgentTests.wait
    run_job = test_agent.AgentTests.run_job

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.s = Store(self.root / "db", Encoder())
        self.s.encoder.name = "synthetic"
        self.key = self.s.issue("A", "one", "Studio", "studio", True)
        self.c = self.s.auth(self.key)
        self.w = self.s.auth(self.s.issue("A", "one", "Codex", "write", True))
        self.identity = ("one", "A")
        self.calls = []
        self.enterContext(patch.object(Assistant, "config", return_value=None))
        self.model = self.enterContext(patch.object(models, "complete", side_effect=self.respond))
        self.app = app_for(self.s, 19741, agent_providers=PROVIDERS)
        self.http = self.enterContext(TestClient(self.app))
        self.http.headers["Authorization"] = "Bearer " + self.key
        self.encoder = self.s.encoder

    def respond(self, provider, model, message):
        self.calls.append((provider, model, message))
        return reply(provider)

    def sample(self, actor=None, **kwargs):
        return self.note(TEXT, "样本复核", actor, **kwargs)

    def args(self, note, mode="progressive", **kw):
        select = dict(notes=test_agent.selected(note), mode=mode, **kw)
        pre = self.post("preview", **select)
        return dict(**select, request_id=new_id(), consent=True, fingerprint=pre["fingerprint"])

    def start(self, n, mode="progressive", **kw):
        return self.post("run", **self.args(n, mode, **kw))["id"]

    def test_ordinary_flash_and_consent_binding_and_daily_totals(self):
        n = self.sample(status="draft")
        another = self.note("不要发送邻居证据。", "其它")
        args = self.args(n)
        preview = self.post("preview", mode="progressive", notes=args["notes"])
        self.assertEqual([r["key"] for r in preview["providers"]], ["flash", "astra"])
        self.assertNotIn("recall-key", json.dumps(preview))
        self.post("run", 403, **dict(args, mode="flash"))
        self.post("run", 403, **dict(args, consent=False))
        self.post("run", 422, **dict(args, provider="other"))
        job = self.post("run", **args)["id"]
        out = self.wait(job)
        self.assertEqual(self.post("run", **args)["id"], job)
        self.assertEqual([s["provider"] for s in out["steps"]], ["flash"])
        self.assertEqual(out["steps"][0]["returned_model"], models.VERSIONS["flash"][-1])
        self.assertEqual(out["route"], {"outcome": "flash", "reasons": []})
        self.assertEqual(out["findings"][-1]["op"], "draft")
        self.assertNotIn(another["body"], self.calls[0][2]["text"])
        self.assertEqual(self.calls[0][2]["text"], preview["text"])
        self.assertEqual(self.model.call_count, 1)
        overview = self.post("overview")
        self.assertEqual(overview["worker"], {"running": True, "pending": 0})
        self.assertEqual(overview["budgets"]["flash"]["tokens"], 180)
        self.assertEqual(overview["budgets"]["astra"]["calls"], 0)
        self.assertIsNone(overview["usage"]["flash"]["estimated_usd"])
        self.assertEqual(sum(overview["usage"]["flash"]["by_day"].values()), 180)
        self.assertEqual(len(self.s.state(self.c)["notes"]), 2)

    def test_progressive_stops_locally_and_only_escalates_for_evidence(self):
        self.sample()
        other = self.sample(self.w, status="draft")
        out = self.wait(self.start(other))
        self.assertEqual(out["route"]["outcome"], "local")
        self.model.assert_not_called()
        third = self.note("检查记录。" + QUOTE, "样本复核二")
        self.model.side_effect = [reply("flash", "决定：已经上线。"), reply("astra")]
        out = self.wait(self.start(third))
        self.assertEqual([s["provider"] for s in out["steps"]], ["flash", "astra"])
        self.assertEqual(out["usage"]["total_tokens"], 360)
        self.assertIn("evidence", out["route"]["reasons"])
        self.assertEqual(out["route"]["outcome"], "astra")
        first, second = self.model.call_args_list
        self.assertEqual(first.args[2], second.args[2])
        self.assertNotIn("已经上线", second.args[2]["text"])
        self.assertNotIn("已经上线", str(out))
        self.assertEqual(self.post("overview")["usage"]["astra"]["estimated_usd"], 0.00272)

    def test_cloud_failure_does_not_change_vendors(self):
        n = self.sample()
        for code in ("model", "auth", "mismatch", "rate", "timeout"):
            self.model.side_effect = models.CallError(code)
            out = self.wait(self.start(n))
            self.assertEqual(out["route"]["outcome"], "review")
            self.assertIn(code, out["route"]["reasons"])
            self.assertEqual(len(out["steps"]), 1)
            self.assertEqual(out["steps"][0]["provider"], "flash")
        stat = self.post("overview")
        self.assertGreater(stat["budgets"]["flash"]["reserved"], 0)
        self.assertEqual(stat["budgets"]["astra"]["calls"], 0)
        self.assertEqual(self.model.call_count, 5)

    def test_local_only_survives_revision_and_blocks_old_grant(self):
        n = self.sample()
        args = self.args(n)
        protected = self.post("private", note=n["id"], revision=n["revision"], enabled=True)
        self.assertIn(n["id"], protected["local_only"])
        self.post("run", 403, **args)
        self.post("preview", 403, mode="astra", notes=test_agent.selected(n))
        self.wait(self.run_job(n))
        n2 = self.note("更新后的内容", id=n["id"], revision=n["revision"])
        self.post("preview", 403, notes=test_agent.selected(n2))
        self.post("private", 409, note=n["id"], revision=1, enabled=False)
        self.post("private", note=n["id"], revision=2, enabled=False)
        self.post("preview", mode="flash", notes=test_agent.selected(n2))
        self.model.assert_not_called()

    def test_budget_control_stale_write_and_one_round(self):
        n = self.sample()
        start = self.post("overview")
        config = start["limits"]
        config["unlimited"] = False
        config["rounds"] = 1
        self.post("settings", previous=start["previous"], limits=config)
        self.post("settings", 400, previous=start["previous"], limits=config)
        self.model.side_effect = [reply("flash", "决定：全部上线。")]
        out = self.wait(self.start(n))
        self.assertIn("budget", out["route"]["reasons"])
        self.assertEqual(len(out["steps"]), 1)
        config["astra"]["calls"] = 0
        self.post("settings", previous=self.post("overview")["previous"], limits=config)
        direct = self.wait(self.start(n, "astra"), "failed")
        self.assertEqual(direct["error"], "budget")
        self.assertEqual(self.model.call_count, 1)
        config["task_tokens"] = 30
        self.post("settings", previous=self.post("overview")["previous"], limits=config)
        self.assertEqual(self.wait(self.start(n, "flash"), "failed")["error"], "budget")
        self.assertEqual(self.model.call_count, 1)

    def test_protected_local_derivatives_and_explicit_privacy(self):
        n = self.sample()
        self.post("private", note=n["id"], revision=1, enabled=True)
        out = self.wait(self.run_job(n))
        i = next(i for i, f in enumerate(out["findings"]) if f["op"] == "draft")
        change = self.post("apply", id=out["id"], slot=i)["changes"][0]
        self.assertIn(change["note"], self.post("overview")["local_only"])
        for text in ("仅限本地：工作流程", "禁止外传", "do not upload", "隐藏\u200b信息"):
            self.post("preview", 400, notes=test_agent.selected(self.note(text)), mode="progressive")
        self.model.assert_not_called()

    def test_question_preview_separate_ephemeral_text_and_no_write(self):
        n = self.sample()
        query = "周五要复核什么？"
        args = self.args(n, mode="astra", question=query, goal="question")
        self.post("run", 403, **dict(args, question="周五去哪里？"))
        self.post(
            "preview",
            400,
            mode="flash",
            notes=args["notes"],
            goal="question",
            question="联系 abc@example.test",
        )
        self.post("preview", 400, mode="flash", notes=args["notes"], goal="question")
        out = self.wait(self.post("run", **args)["id"])
        self.assertEqual(out["answers"][0]["evidence"], [dict(source=1, quote=QUOTE)])
        self.assertEqual(out["findings"], [])
        self.assertEqual(json.loads(self.calls[0][2]["text"])["question"], query)
        self.post("apply", 409, id=out["id"], slot=0)
        with self.s.db() as db:
            self.assertNotIn(
                query,
                repr(tuple(db.execute("SELECT * FROM agent_jobs WHERE id=?", (out["id"],)).fetchone())),
            )
        self.assertEqual(out["steps"][0]["provider"], "astra")

    def test_interrupt_while_first_remote_step_inflight(self):
        entered, release = Event(), Event()

        def block(*args):
            entered.set()
            release.wait(5)
            return reply("flash", "决定：全部上线。")

        self.model.side_effect = block
        n = self.sample()
        uid = self.start(n)
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.post("get", id=uid)["steps"][0]["status"], "running")
            self.post("private", note=n["id"], revision=1, enabled=True)
        finally:
            release.set()
        test_agent.until(lambda: self.post("get", id=uid)["steps"][0]["status"] == "interrupted")
        self.wait(uid, "cancelled")
        self.assertEqual(self.model.call_count, 1)

    def test_graph_action_and_reversal(self):
        target = self.note("排班冲突", "蓝色", record=record())
        n = self.note("排班冲突复现", "复核", record=record())
        job = self.run_job(n)
        out = self.wait(job)
        self.assertTrue(out["findings"][0]["linkable"])
        link = self.post("link", id=job, slot=0)
        self.assertEqual(link["state"], "ready")
        self.assertTrue(link["changes"][0]["can_undo"])
        self.assertEqual(self.s.read(self.c, n["id"])["related"], [target["id"]])
        self.post("link", 409, id=job, slot=0)
        after = self.post("undo", id=job, slot=0)
        self.assertEqual(after["state"], "ready")
        self.assertEqual(after["notes"][0]["revision"], 3)
        self.assertFalse(after["changes"][0]["can_undo"])
        self.assertFalse(self.s.read(self.c, n["id"])["related"])

    def plan(self, **kw):
        args = dict(kind="incremental", mode="progressive", client=self.w["id"], minutes=15)
        args.update(kw)
        preview = self.post("plan_preview", **args)
        self.post("plan_enable", 403, **args)
        auth = dict(**args, fingerprint=preview["fingerprint"], consent=True)
        self.post("plan_enable", 403, **dict(auth, minutes=720))
        return self.post("plan_enable", **auth)["id"]

    def tick(self):
        result = plans.tick(self.s, lambda identity: PROVIDERS, now=time.time() + 1000)
        # A production tick wakes the worker. In this deterministic test expose the queued claim.
        if result:
            with self.s.db() as db:
                job = dict(db.execute("SELECT * FROM agent_jobs ORDER BY rowid DESC LIMIT 1").fetchone())
            if job["state"] == "queued":
                q = agent_queue.Queue(self.s, None, providers=PROVIDERS)
                claimed = q.claim(job["mode"] != "local")
                if claimed:
                    q.execute(claimed)
            return job["id"]
        return None

    def test_changed_material_only_per_credential_and_stop(self):
        self.sample(self.w, status="draft")
        pid = self.plan()
        self.assertEqual(self.post("overview")["plans"][0]["pending"], 0)
        other = self.s.auth(self.s.issue("A", "one", "Codex", "write", True))
        self.sample(other, status="draft")
        self.sample()
        current = self.sample(self.w, status="draft")
        guarded = self.note("有个人邮箱 person@example.test", "用户联系", self.w, status="draft")
        pending = self.post("overview")["plans"][0]
        self.assertEqual(pending["pending"], 2)
        self.assertEqual(pending["client"], self.w["id"])
        job = self.tick()
        out = self.wait(job)
        self.assertEqual([n["id"] for n in out["notes"]], [current["id"]])
        self.assertNotIn(guarded["body"], str(out))
        self.assertEqual(self.post("overview")["plans"][0]["skipped"], 1)
        self.assertIsNone(self.tick())
        self.post("plan_disable", id=pid)
        self.assertEqual(self.post("overview")["plans"], [])
        self.sample(self.w, status="draft")
        self.assertIsNone(self.tick())

    def test_no_overlapping_plan_and_revoke_unattended(self):
        self.plan()
        self.plan()
        self.assertEqual(len(self.post("overview")["plans"]), 1)
        self.sample(self.w, status="draft")
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.w["id"],))
        self.assertFalse(self.post("overview")["plans"])
        self.assertIsNone(self.tick())
        self.model.assert_not_called()
        self.post("plan_preview", 403, kind="projects", mode="flash", minutes=60, client=self.w["id"])

    def test_scheduled_work_respects_revision_and_private_markers(self):
        self.plan()
        first = self.sample(self.w, status="draft")
        second = self.sample(self.w, status="draft")
        self.post("private", note=first["id"], revision=1, enabled=True)
        self.note("编辑后勿再发", id=second["id"], revision=1, status="draft")
        self.assertIsNone(self.tick())
        self.model.assert_not_called()

    def test_schedule_boundaries(self):
        t = datetime(2026, 12, 16, 1, 50, tzinfo=policy.SHANGHAI)
        next_day = datetime.fromtimestamp(plans.next_due(1440, t.timestamp()), policy.SHANGHAI)
        self.assertEqual((next_day.day, next_day.hour), (16, 2))
        week = datetime.fromtimestamp(plans.next_due(10080, t.timestamp()), policy.SHANGHAI)
        self.assertEqual((week.weekday(), week.hour), (0, 2))
        self.assertGreater(plans.next_due(10080, week.timestamp()), week.timestamp())
        self.assertEqual(plans.next_due(15, t.timestamp()), t.timestamp() + 900)

    def test_read_only_local_answer_does_not_activate_a_model_or_an_agent_job(self):
        self.sample()
        response = self.http.post("/v1/ask", json={"query": "样本复核"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["sources"])
        self.assertFalse(self.post("list")["items"])
        self.model.assert_not_called()


class RestartAndWeb(unittest.TestCase):
    def test_restart_never_replays_cloud_and_local_check_survives_without_browser(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        store = Store(root, Stub())
        c = store.auth(store.issue("A", "P", "Studio", "studio", True))
        w = store.auth(store.issue("A", "P", "Writer", "write", True))
        q = agent_queue.Queue(store, None, providers=PROVIDERS)
        with store.db(True) as db:
            db.execute("INSERT INTO agent_watch VALUES ('P','A','now')")
            for mode in ("flash", "astra", "progressive"):
                db.execute(
                    """INSERT INTO agent_jobs(id,project,owner,mode,goal,refs,state,created,updated)
                    VALUES(?,'P','A',?,'organize','[]','checking','then','then')""",
                    (new_id(), mode),
                )
            db.execute("DELETE FROM clients WHERE id=?", (c["id"],))
        with patch.object(models, "complete", side_effect=AssertionError) as remote:
            with TestClient(app_for(store, 19741, agent_providers=PROVIDERS)):
                store.save(w, dict(title="测试", body="检查新草稿。", status="draft"))

                def done():
                    with store.db() as db:
                        return db.execute(
                            "SELECT 1 FROM agent_jobs WHERE mode='watch' AND state='ready'"
                        ).fetchone()

                test_agent.until(done)
                with store.db() as db:
                    self.assertEqual(
                        db.execute("SELECT count(*) FROM agent_jobs WHERE state='cancelled'").fetchone()[
                            0
                        ],
                        3,
                    )
            remote.assert_not_called()
        self.assertFalse(q.questions)

    def test_https_proxy_no_cookie_crossover(self):
        w = test_web_portal.WebTests()
        w.setUp()
        self.addCleanup(w.doCleanups)
        for path in ("agent", "ask"):
            self.assertEqual(w.post(path, {}).status_code, 401)
        w.login()
        for file in ("agent.css", "agent.js", "control.css", "control.js"):
            r = w.http.get("/" + file, headers=w.headers)
            self.assertEqual(r.status_code, 200)
            self.assertIn("no-store", r.headers["cache-control"])
        self.assertEqual(w.post("agent", {"op": "overview"}).status_code, 200)
        self.assertEqual(w.post("ask", {"query": "本地查证"}).status_code, 200)
        self.assertEqual(
            w.post("agent", {"op": "settings", "limits": {"secret": "opaque"}}).status_code, 422
        )
        wrong = {**w.headers, "Origin": "https://elsewhere.invalid"}
        self.assertEqual(
            w.http.post("/studio/agent", headers=wrong, json={"op": "list"}).status_code, 403
        )
        self.assertNotEqual(
            w.http.post("/v1/studio/agent", headers=w.headers, json={"op": "list"}).status_code, 200
        )


class NetworkBoundary(unittest.TestCase):
    def wire(self, **extra):
        result = dict(
            model=models.VERSIONS["flash"][-1],
            usage=USAGE,
            choices=[
                dict(finish_reason="stop", message=dict(role="assistant", content='{"proposals":[]}'))
            ],
        )
        return json.dumps(dict(result, **extra)).encode()

    def test_strict_reply_and_incomplete_paths(self):
        self.assertEqual(models.decode("flash", self.wire(), "test-only").usage, USAGE)
        for raw in (
            self.wire(model="other"),
            self.wire(choices=[]),
            self.wire(choices=[{}]),
            self.wire(choices=[dict(finish_reason="length", message={})]),
            b"{}",
            b"[]",
        ):
            with self.assertRaises(models.CallError):
                models.decode("flash", raw, "test-only")
        with self.assertRaises(models.CallError):
            models.decode(
                "flash",
                self.wire(
                    choices=[
                        dict(
                            finish_reason="stop",
                            message=dict(
                                role="assistant", content='{"proposals":[],"other":"test-only"}'
                            ),
                        )
                    ]
                ),
                "test-only",
            )
        self.assertFalse(models.counters(dict(input_tokens=15, output_tokens=5, total_tokens=1)))
        self.assertFalse(models.counters(dict(input_tokens=0, output_tokens=False, total_tokens=0)))

    def test_pinned_endpoint_before_opening_credential(self):
        with patch.object(models, "Vault", side_effect=AssertionError) as vault:
            for url in ("https://example.test", "https://api.openai.com/v1/responses?x=1", FLASH_URL):
                with self.assertRaises(models.CallError):
                    models.complete(
                        "astra", Assistant(url, tools.ASTRA, PROVIDERS["astra"].key_path), {}
                    )
        vault.assert_not_called()

    def test_sandbox_never_loads_production_credentials(self):
        with (
            tempfile.TemporaryDirectory() as home,
            patch("agent_config.load", side_effect=AssertionError) as loader,
        ):
            q = agent_queue.Queue(Store(home, Stub()), None)
            self.assertFalse(q.providers)
            loader.assert_not_called()
