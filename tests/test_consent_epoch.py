"""Synthetic, offline regression tests for host and server consent boundaries."""
from contextlib import closing
import json
import os
import sqlite3
import time
from unittest import TestCase
from unittest.mock import patch

from adapters.codex_hook import run
from adapters.recall import delivery, turn_consent
from connect import provision
import learn_store
import learn_worker
import test_host_learning as hosts
import test_learning_http as gateway
import test_learning_store as cases


PAUSE = "本次会话不要记忆"
RESUME = "请恢复本次会话的自动记忆。"
ASK = "海蓝服务的部署位置在哪里？"
ANSWER = "已经完成。"


class ConsentEpoch(TestCase):
    def setUp(self):
        self.host = hosts.HostLearning()
        self.server = cases.LearningTests()
        for lab in (self.host, self.server):
            self.addCleanup(lab.doCleanups)
            lab.setUp()
        self.now = int(time.time()) + 1
        self.enterContext(patch("time.time", side_effect=lambda: self.now))
        self.server.enable()

    def remote(self, path, body=None, **kwargs):
        self.assertEqual(path, "learning")
        actor = getattr(self.server, body["channel"])
        return learn_store.enqueue(self.server.queue, actor, learn_store.Delivery(**body))

    def test_start_time_survives_delayed_sync_and_later_reactivation(self):
        s, h = self.server, self.host
        p = h.provider("cli")
        s.setup_mode(False)
        self.now += 5
        initial = self.now
        run(dict(h.event, prompt=cases.ACTIVE), h.config)
        p.on_turn_start(1, cases.ACTIVE)
        self.now += 60
        s.setup_mode()
        self.now += 180
        run(dict(h.stop, last_assistant_message=ANSWER), h.config)
        self.assertTrue(p.sync_turn(cases.ACTIVE, ANSWER, session_id=p.session))
        h.send.side_effect = self.remote
        for api in (h.api, p.api):
            h.marker = delivery._location(api)
            self.assertEqual(h.jobs()[0]["occurred_at"], initial)
            delivery.flush(api)
            self.assertFalse(h.jobs())
        self.assertEqual(s.overview()["total"], 0)
        self.assertFalse(learn_worker.batch(s.queue, False))

    def test_late_codex_stop_does_not_resurrect_an_older_value(self):
        s, h = self.server, self.host
        run(dict(h.event, prompt=cases.ACTIVE), h.config)
        self.now += 60
        self.assertEqual(s.turn(cases.UPDATE, s.hermes)["status"], "pending")
        self.now += 50
        run(dict(h.stop, last_assistant_message=ANSWER), h.config)
        h.send.side_effect = self.remote
        delivery.flush(h.api)
        self.assertTrue(learn_worker.batch(s.queue, False))
        self.assertEqual(s.overview()["items"][0]["status"], "ignored")
        self.assertFalse(s.store.search(s.hermes, "海蓝"))

    def test_reopen_never_relabels_previous_jobs_or_a_staged_turn(self):
        s, h = self.server, self.host
        s.bind(s.codex, False)
        run(dict(h.event, prompt=hosts.SAVED), h.config)
        run(dict(h.event, turn_id="staged", prompt=cases.ACTIVE), h.config)
        s.bind(s.codex)
        self.assertEqual(len(h.jobs()), 1)
        h.send.side_effect = TimeoutError()
        self.assertEqual(delivery.flush(h.api), 1)
        self.now += 2
        h.send.side_effect = self.remote
        delivery.flush(h.api)
        self.assertFalse(h.jobs())
        self.assertEqual(s.overview()["total"], 0)
        self.now += 1
        run(dict(h.stop, turn_id="staged", last_assistant_message=ANSWER), h.config)
        self.assertNotIn("epoch", h.jobs()[0])
        delivery.flush(h.api)
        self.assertEqual(s.overview()["total"], 0)
        self.now += 1
        run(dict(h.event, turn_id="new", prompt=cases.PIN), h.config)
        self.assertIn("epoch", h.jobs()[0])
        delivery.flush(h.api)
        self.assertTrue(learn_worker.batch(s.queue, False))
        self.assertEqual(s.overview()["items"][0]["status"], "added")
        self.assertEqual(s.overview()["total"], 1)

    def test_offline_skew_legacy_window_and_cross_client_epoch(self):
        s = self.server
        s.bind(s.codex, False)
        ahead = s.payload(cases.ACTIVE, occurred_at=self.now + 60)
        self.now += 12
        s.bind(s.codex)
        old = learn_store.enqueue(s.queue, s.codex, ahead)
        self.assertEqual((old["status"], old["accepted"]), ("ignored", 0))
        self.assertEqual(s.turn(cases.PIN, s.hermes, epoch=old["epoch"])["status"], "ignored")
        self.assertEqual(s.turn(cases.PIN, s.hermes)["status"], "added")
        s.setup_mode(False)
        s.setup_mode()
        t = self.now
        self.now += 240
        for moment in (t, t + 120):
            self.assertEqual(s.turn(cases.ACTIVE, occurred_at=moment)["status"], "ignored")
        stale = s.turn(cases.ACTIVE, epoch=old["epoch"])
        self.assertEqual(stale["status"], "ignored")
        self.assertTrue(old["epoch"] != stale["epoch"])
        # A legacy client can resume when both timestamps clear the clock-skew margin.
        self.assertEqual(s.turn(cases.ACTIVE, occurred_at=t + 121)["status"], "added")

    def test_device_pause_and_studio_revocation_cannot_be_overridden(self):
        s = self.server
        who = learn_store.identity(s.codex)
        proof = "f" * 64
        with s.store.db(True) as db:
            learn_store.pin(db, who, s.codex["id"], proof)

        def change(value):
            learn_store.device_consent(s.store, s.codex, learn_store.DeviceConsent(enabled=value), proof)

        change(False)
        old = s.payload(cases.ACTIVE)
        change(True)
        self.assertEqual(learn_store.enqueue(s.queue, s.codex, old), dict(status="disabled", accepted=0))
        reply = learn_store.enqueue(s.queue, s.codex, old, proof)
        self.assertEqual(reply["status"], "ignored")
        new = s.payload(cases.PIN, epoch=reply["epoch"])
        self.assertEqual(learn_store.enqueue(s.queue, s.codex, new, proof)["accepted"], 1)
        s.bind(s.codex, False)
        with self.assertRaises(PermissionError):
            change(True)
        self.assertFalse(learn_worker.batch(s.queue, False))
        with s.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (s.codex["id"],))
            self.assertFalse(db.execute("SELECT 1 FROM learn_epochs WHERE client=?", (s.codex["id"],)).fetchone())


    def test_both_hosts_drop_only_the_paused_sessions_offline_work(self):
        h = self.host
        run(dict(h.event, prompt=hosts.SAVED), h.config)
        run(dict(h.event, prompt=hosts.SAVED, session_id="separate"), h.config)
        run(dict(h.event, prompt=PAUSE, turn_id="stop"), h.config)
        self.assertEqual(len(h.jobs()), 1)
        h.send.return_value = hosts.REPLY
        delivery.flush(h.api)
        h.send.assert_called_once()
        h.send.reset_mock()
        p = h.provider("cli")
        p.on_turn_start(1, hosts.SAVED)
        self.assertTrue(p.sync_turn(hosts.SAVED, ANSWER, session_id=p.session))
        h.marker = delivery._location(p.api)
        self.assertEqual(len(h.jobs()), 1)
        p.on_turn_start(2, PAUSE)
        self.assertFalse(h.jobs())
        delivery.flush(p.api)
        h.send.assert_not_called()

    def test_worker_rechecks_even_if_pause_cannot_clean_the_queue(self):
        h = self.host
        run(dict(h.event, prompt=hosts.SAVED), h.config)
        self.assertTrue(turn_consent.pause(h.api, "codex", h.event["session_id"]))
        self.assertEqual(len(h.jobs()), 1)
        delivery.flush(h.api)
        h.send.assert_not_called()
        self.assertFalse(h.jobs())

    def test_hermes_end_blocks_late_callbacks_and_stale_prefetch(self):
        h = self.host
        p = h.provider("cli")
        p.on_turn_start(1, cases.ACTIVE)
        self.assertTrue(p._ticks)

        def delayed(*args, **kwargs):
            p.on_session_end([])
            return {"text": "late", "items": [{}]}

        h.send.side_effect = delayed
        self.assertFalse(p.prefetch(cases.ACTIVE))
        self.assertFalse(p.ready or p._ticks or p.recall_status())
        self.assertFalse(p.prefetch(cases.ACTIVE))
        self.assertIsNone(p.sync_turn(cases.ACTIVE, ANSWER, session_id=p.session))
        self.assertIn("error", json.loads(p.handle_tool_call("recall_search", {"query": ASK})))
        h.send.assert_called_once()
        self.assertFalse(delivery._location(p.api).exists())

    def test_read_only_hermes_keeps_a_pause_on_reload_and_compression(self):
        h = self.host
        p = h.provider("cli")
        p.on_turn_start(1, PAUSE)
        cfg = p.api.path
        cfg.write_text(json.dumps(dict(json.loads(cfg.read_text()), learning=False, capture="off")))
        p = h.provider("cli")
        p.on_turn_start(2, ASK)
        self.assertFalse(p.prefetch(ASK))
        p.on_session_switch("compressed", reason="compression", parent_session_id=p.session)
        p.on_turn_start(3, ASK)
        self.assertFalse(p.prefetch(ASK))
        p.on_turn_start(4, RESUME)
        self.assertFalse(p.ready)
        h.send.assert_not_called()
        p.on_turn_start(5, ASK)
        self.assertTrue(p.prefetch(ASK))

    def test_missing_codex_metadata_can_restrict_but_never_resume(self):
        h = self.host
        cfg = provision(h.root / "strict", h.source, "codex", h.main, learning=True,
                        learning_identity="codex_desktop") / "recall.json"
        self.enterContext(patch.dict(os.environ, {"CODEX_HOME": str(cfg.parent)}))

        def submit(index, text):
            return run(dict(h.event, turn_id=str(index), prompt=text), cfg)

        self.assertFalse(submit(1, PAUSE))
        self.assertFalse(submit(2, RESUME))
        self.assertFalse(submit(3, ASK))
        with closing(sqlite3.connect(cfg.parent / "state_5.sqlite")) as db, db:
            db.execute("CREATE TABLE threads(id, source, thread_source, agent_path, attached_thread_parent_id, originator)")
            db.execute("INSERT INTO threads VALUES(?, 'vscode', 'user', NULL, NULL, 'Codex Desktop')",
                       (h.event["session_id"],))
        self.assertFalse(submit(4, ASK))
        self.assertFalse(submit(5, RESUME))
        h.send.assert_not_called()
        self.assertTrue(submit(6, ASK))


class EpochHTTP(TestCase):
    """The ASGI transport has no external socket or installed client."""
    setUp = gateway.NetworkLearning.setUp
    invitation = gateway.NetworkLearning.invitation

    def test_reopened_installation_only_returns_receipt_to_verified_holder(self):
        invite = self.invitation(self.private)
        root = "/v1/learning"
        response = self.http.post(root + "/activate", json=invite, headers=self.api)
        self.assertEqual(response.status_code, 200)
        proof = cases.digest("recall-learning-v1:" + invite["invitation"])
        installed = {**self.api, "X-Recall-Learning-Proof": proof}
        payload = dict(event_id="1" * 64, channel="codex", occurred_at=int(time.time()),
                       items=[dict(origin="user", snippet=cases.ACTIVE)])
        for enabled in (False, True):
            reply = self.http.post(root + "/device", json={"enabled": enabled}, headers=installed)
            self.assertEqual(reply.status_code, 200)
        for headers, channel in ((self.api, "codex"), (installed, "api")):
            reply = self.http.post(root, json=dict(payload, channel=channel), headers=headers).json()
            self.assertEqual(reply, dict(status="disabled", accepted=0))
        stale = self.http.post(root, json=payload, headers=installed).json()
        self.assertEqual((stale["status"], stale["accepted"]), ("ignored", 0))
        with self.s.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM learn_events").fetchone())
        fresh = dict(payload, event_id="2" * 64, occurred_at=int(time.time()), epoch=stale["epoch"])
        self.assertEqual(self.http.post(root, json=fresh, headers=self.api).json()["accepted"], 0)
        self.assertEqual(self.http.post(root, json=fresh, headers=installed).json()["accepted"], 1)
        with self.s.db() as db:
            records = db.execute("SELECT * FROM learn_events").fetchall()
            self.assertEqual(len(records), 1)
            self.assertTrue(all(stale["epoch"] not in str(tuple(row)) for row in records))
