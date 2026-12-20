"""Calibration of the real personal policy and worker stack. No network providers."""

import json
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_learning_store as samples
from fastapi.testclient import TestClient
from test_agent_pipeline import PROVIDERS
from test_store import Stub

import agent_models
import agent_queue
import automation_api as api
import automation_policy as policy
import learn_store
import learn_worker
import managed_learning
import memory_events
from adapters import Recall
from adapters.recall import activity
from memory import Store
from recall import app_for


class SpaceControl(TestCase):
    who = ("lab", "a")
    endpoint = "/v1/studio/automation"
    payload = samples.LearningTests.payload

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = Store(self.root / "store", Stub())
        self.queue = agent_queue.Queue(self.store, None, providers=PROVIDERS)
        self.counter = 0
        self.admin_key = self.store.issue("a", "lab", "Owner", "studio", True)
        self.admin = self.store.auth(self.admin_key)
        self.writer_key = self.store.issue("a", "lab", "codex", "write", True)
        self.codex = self.store.auth(self.writer_key)
        self.other = self.store.auth(self.store.issue("b", "lab", "Peer", "studio", True))
        self.proof = secrets.token_hex(32)
        with self.store.db(True) as db:
            learn_store.bump(db, self.who)
            db.execute("UPDATE learn_settings SET enabled=1")
            learn_store.bind(db, self.who, self.codex["id"], True, "codex", "Test")
            learn_store.pin(db, self.who, self.codex["id"], self.proof)
        self.call = self.enterContext(
            patch.object(agent_models, "complete", side_effect=AssertionError("unexpected cloud"))
        )

    def cmd(self, command, **kw):
        return api.manage(self.queue, self.admin, command(**kw))

    def switch(self, mode, providers=(), **kw):
        options = dict(mode=mode, providers=list(providers), **kw)
        preview = self.cmd(api.Preview, op="preview", **options)
        return self.cmd(
            api.Apply, op="apply", consent=True, fingerprint=preview["fingerprint"], **options
        )

    def test_preview_bound_to_grants_owner_snapshot_and_model(self):
        http = TestClient(app_for(self.store, 19741, agent_providers=PROVIDERS))
        self.addCleanup(http.close)

        def send(key, **p):
            return http.post(self.endpoint, json=p, headers={"Authorization": "Bearer " + key})

        self.assertEqual(send(self.writer_key, op="overview").status_code, 403)
        dashboard = send(self.admin_key, op="overview").json()
        self.assertEqual(dashboard["mode"], "legacy")
        self.assertEqual(dashboard["usage"]["total_tokens"], 0)
        self.assertIsNone(dashboard["connections"][0]["activity"])
        self.assertEqual(
            send(self.admin_key, op="preview", mode="local", providers=["flash"]).status_code, 400
        )
        options = dict(mode="managed", providers=["flash"])
        checked = send(self.admin_key, op="preview", **options).json()
        self.assertTrue(checked["connections"][0]["cloud"])
        self.assertNotIn(self.proof, json.dumps(checked))
        command = dict(op="apply", fingerprint=checked["fingerprint"], consent=True, **options)
        self.assertEqual(send(self.admin_key, **{**command, "consent": False}).status_code, 409)
        with self.assertRaises(learn_store.Stale):
            api.manage(self.queue, self.other, api.Apply(**command))
        with self.store.db(True) as db:
            learn_store.pin(db, self.who, self.codex["id"], secrets.token_hex(32))
        self.assertEqual(send(self.admin_key, **command).status_code, 409)
        self.assertEqual(send(self.admin_key, op="overview").json()["generation"], 0)
        self.call.assert_not_called()

    def test_mode_changes_invalidate_old_grants_late_captures_and_replay(self):
        self.switch("managed", ["flash"])
        event = self.payload(samples.ACTIVE)

        def enqueue():
            return learn_store.enqueue(self.queue, self.codex, event, self.proof)["status"]

        self.assertEqual(enqueue(), "queued")
        self.switch("paused")
        self.assertEqual(enqueue(), "disabled")
        self.assertFalse(learn_worker.batch(self.queue, False))
        self.assertFalse(managed_learning.batch(self.queue, False))
        with self.store.db() as db:
            self.assertFalse(policy.targets(db))
            self.assertFalse(policy.allows(db, self.who, "maintain"))
            self.assertEqual(
                tuple(db.execute("SELECT status,evidence FROM learn_events").fetchone()), ("ignored", "")
            )
        self.switch("local")
        self.assertEqual(enqueue(), "ignored")
        with self.store.db() as db:
            self.assertEqual(policy.targets(db), [self.who])
            self.assertFalse(policy.allows(db, self.who, "cloud", provider="astra", topic="anything"))
        self.call.assert_not_called()

    def test_paired_source_only_and_no_extra_grant_for_other_client(self):
        self.switch("managed", ["flash"])
        event = self.payload(samples.ACTIVE)
        self.assertEqual(
            learn_store.enqueue(self.queue, self.codex, event, self.proof)["status"], "queued"
        )
        learn_worker.batch(self.queue, False)
        with self.store.db(True) as db:
            ref = memory_events.changes(db, self.who)[0]
            self.assertEqual((ref["source"], ref["client"]), ("learning", self.codex["id"]))
            self.assertTrue(policy.cloud_allowed(db, self.who, self.queue, "flash", [ref]))
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "astra", [ref]))
            self.assertFalse(policy.cloud_allowed(db, ("lab", "b"), self.queue, "flash", [ref]))
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who, ref["note"]))
            self.assertFalse(policy.cloud_allowed(db, self.who, self.queue, "flash", [ref]))
        self.switch("managed", ["flash"], sources=[])
        self.assertFalse(self.cmd(api.Overview, op="overview")["connections"][0]["authorized"])
        self.call.assert_not_called()

    def test_signed_counts_cannot_authorize_or_cross_spaces(self):
        path = self.root / "test.json"
        path.write_text(
            json.dumps(
                dict(
                    url="http://127.0.0.1:1",
                    token=self.writer_key,
                    learning_proof=self.proof,
                    learning=True,
                )
            )
        )
        path.chmod(0o600)
        client = Recall(path)
        activity.record(client, "started", "skipped")
        header = activity.header(client)
        self.assertTrue(header)
        http = TestClient(app_for(self.store, 19741, agent_providers={}))
        self.addCleanup(http.close)

        def observe(value):
            r = http.post(
                "/v1/context",
                json=dict(query="周报语言", limit=4),
                headers={"X-Recall-Activity": value, "Authorization": "Bearer " + self.writer_key},
            )
            self.assertEqual(r.status_code, 200)

        observe(header + "x")
        self.assertIsNone(self.cmd(api.Overview, op="overview")["connections"][0]["activity"])
        observe(header)
        grant = self.cmd(api.Overview, op="overview")["connections"][0]
        self.assertFalse(grant["authorized"])
        self.assertEqual(grant["activity"]["skipped"], 1)
        self.assertEqual(
            api.manage(self.queue, self.other, api.Overview(op="overview"))["connections"], []
        )
        with self.store.db(True) as db:
            learn_store.pin(db, self.who, self.codex["id"], secrets.token_hex(32))
        observe(header)
        self.assertIsNone(self.cmd(api.Overview, op="overview")["connections"][0]["activity"])
