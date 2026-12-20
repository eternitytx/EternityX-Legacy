"""Verify local operator commands without opening a real user's profile."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_agent_pipeline import PROVIDERS
from test_store import Stub

import agent_plans
import keeper_state
from agent_queue import Queue
from agent_setup import run
from memory import Store, new_id


class Enrollment(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.dict("os.environ", RECALL_PROFILE=str(home)))
        self.load = self.enterContext(patch("agent_config.load", return_value=PROVIDERS))
        self.send = self.enterContext(patch("agent_models.complete", side_effect=AssertionError))
        root = home / "Recall"
        root.mkdir(0o700)
        config = root / "config"
        config.mkdir(0o700)
        path = config / "studio.json"
        path.write_text(json.dumps({"user": "A", "project": "P"}))
        path.chmod(0o600)
        self.s = Store(root / "data", Stub())
        self.w = self.client()
        self.h = self.client(name="Hermes")
        self.pair = [self.w["id"], self.h["id"]]
        self.queue = Queue(self.s, None, providers=PROVIDERS)
        with self.s.db(True) as db:
            keeper_state.configure(db, ("P", "A"), PROVIDERS, True, True)

    def client(self, name="Codex", user="A", project="P", network=True, auto=False, access="write"):
        return self.s.auth(
            self.s.issue(user, project, name, access, True, auto=auto, network=network),
            network=network,
        )

    def change(self, *arguments):
        info = run(["preview", *arguments])
        self.assertNotIn("recall-key", json.dumps(info))
        return run(["apply", *arguments, "--confirm", info["fingerprint"]])["clients"]

    def write(self, writer, label):
        return self.s.save(
            writer,
            {
                "title": label,
                "body": "决定：每周五复核样本。",
                "kind": "fact",
                "status": "draft",
                "scope": "private",
                "event_id": label,
            },
        )

    def test_progress_after_authorization_only_and_idempotence(self):
        self.write(self.w, "before")
        args = [*self.pair, "--consult"]
        first = self.change(*args)
        self.assertEqual(first, self.change(*args))
        self.assertEqual(len({row["plan"] for row in first}), 2)
        self.assertTrue(all(r["consult_granted"] and r["mode"] == "local" for r in first))
        self.assertEqual(run(["flush", *self.pair])["advanced"], 0)
        self.write(self.client(), "same-name")
        self.write(self.w, "codex")
        self.write(self.w, "codex")
        self.write(self.h, "hermes")
        self.assertEqual(run(["flush", *self.pair])["advanced"], 2)
        self.assertEqual(run(["flush", *self.pair])["advanced"], 0)
        self.assertTrue(agent_plans.tick(self.s, self.queue.providers_for))
        for _ in self.pair:
            job = self.queue.claim(False)
            self.assertEqual(job["mode"], "local")
            self.assertEqual(len(json.loads(job["refs"])), 1)
            self.queue.execute(job)
        result = run(["status", *self.pair])
        self.assertEqual(result["automation"], {"enabled": True, "cloud": True})
        self.assertEqual([r["jobs"] for r in result["clients"]], [{"ready": 1}, {"ready": 1}])
        self.send.assert_not_called()
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM notes").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger").fetchone()[0], 0)

    def test_preview_bound_to_clients_scope_and_prior_state(self):
        token = run(["preview", *self.pair])["fingerprint"]
        for selected in ([*self.pair, "--consult"], self.pair[:1], [*self.pair, "--revoke"]):
            with self.assertRaises(PermissionError):
                run(["apply", *selected, "--confirm", token])
        self.assertFalse(any(r["plan"] for r in run(["status", *self.pair])["clients"]))
        self.change(self.w["id"])
        with self.assertRaises(PermissionError):
            run(["apply", *self.pair, "--confirm", token])
        with self.assertRaises(PermissionError):
            run(["flush", *self.pair])
        self.assertFalse(run(["status", self.h["id"]])["clients"][0]["plan"])

    def test_no_implicit_cloud_and_revocation_without_providers(self):
        self.assertFalse(self.change(self.w["id"])[0]["consult_granted"])
        self.change(*self.pair, "--consult")
        self.write(self.w, "to-cancel")
        run(["flush", self.w["id"]])
        agent_plans.tick(self.s, self.queue.providers_for)
        self.load.side_effect = PermissionError()
        row = self.change(self.w["id"], "--consult", "--revoke")[0]
        self.assertFalse(row["plan"] or row["consult_granted"])
        self.assertIsNone(self.queue.claim(False))
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT state FROM agent_jobs").fetchone()[0], "cancelled")
            self.assertTrue(keeper_state.permitted(db, ("P", "A"), PROVIDERS, self.h["id"]))

    def test_deny_wrong_scope_and_unrelated_plans(self):
        for rejected in (
            self.client(network=False),
            self.client(access="read"),
            self.client(user="B"),
            self.client(project="Q"),
            self.client(auto=True),
            {"id": new_id()},
        ):
            with self.assertRaises(PermissionError):
                run(["preview", self.w["id"], rejected["id"]])
        with self.s.db(True) as db:
            keeper_state.configure(db, ("P", "A"), PROVIDERS, True, False)
        with self.assertRaises(PermissionError):
            self.change(*self.pair, "--consult")
        self.change(*self.pair)
        with self.s.db(True) as db:
            db.execute("UPDATE agent_plans SET minutes=60 WHERE client=?", (self.h["id"],))
        with self.assertRaises(PermissionError):
            self.change(*self.pair, "--revoke")
        self.assertTrue(all(r["plan"] for r in run(["status", *self.pair])["clients"]))

    def test_running_worker_and_explicit_consult_are_independent(self):
        import test_agent_pipeline as pipeline
        from fastapi.testclient import TestClient
        from test_agent import until

        from assist import Assistant
        from recall import app_for

        token = self.s.issue("A", "P", "Test", "write", True, network=True)
        client = self.s.auth(token, network=True)
        self.change(client["id"], "--consult")
        claim = self.s.save(
            client,
            {
                "title": "样本复核",
                "body": pipeline.TEXT,
                "kind": "fact",
                "scope": "private",
                "status": "active",
            },
        )
        run(["flush", client["id"]])
        self.send.side_effect = [
            pipeline.reply("flash", "决定：全部上线。"),
            pipeline.reply("astra"),
        ]
        with patch.object(Assistant, "config", return_value=None):
            app = app_for(self.s, 19741, agent_providers=PROVIDERS)
        with TestClient(app, headers={"Authorization": "Bearer " + token}) as api:
            until(lambda: run(["status", client["id"]])["clients"][0]["jobs"].get("ready"))
            query = {"query": "样本复核", "depth": "deep"}
            # A generic writer cannot confirm its own decision. Only the owner
            # can promote the draft before this independent consultation.
            self.assertEqual(claim["status"], "draft")
            self.assertEqual(api.post("/v1/ask", json=query).json()["sources"], [])
            studio = self.s.auth(self.s.issue("A", "P", "Studio", "studio", True))
            self.s.save(studio, dict(id=claim["id"], revision=claim["revision"],
                                     title=claim["title"], body=claim["body"], status="active"))
            self.assertTrue(api.post("/v1/ask", json=query).json()["sources"])
            self.send.assert_not_called()
            result = api.post("/v1/consult", json=query)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual([c.args[0] for c in self.send.call_args_list], ["flash", "astra"])
            self.assertNotIn("全部上线", result.json()["answer"])
            self.change(client["id"], "--consult", "--revoke")
            self.assertEqual(api.post("/v1/consult", json=query).status_code, 403)
        with self.s.db() as db:
            self.assertEqual(
                db.execute("SELECT sum(total_tokens) FROM agent_ledger").fetchone()[0], 360
            )
            self.assertTrue(db.execute("SELECT 1 FROM keeper_events WHERE kind='巡检'").fetchone())
