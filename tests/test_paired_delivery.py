"""Synthetic verified installations connected to a fresh learning store."""
import json
import secrets
import time
from unittest import TestCase
from unittest.mock import patch

import learn_store
import learn_worker
import test_host_learning as hosts
import test_learning_store as cases
from adapters import Recall
from adapters.recall import delivery, turn_consent


class PairedDelivery(TestCase):
    def setUp(self):
        self.host = hosts.HostLearning()
        self.server = cases.LearningTests()
        for lab in (self.host, self.server):
            self.addCleanup(lab.doCleanups)
            lab.setUp()
        self.clock = int(time.time()) + 5
        self.enterContext(patch("time.time", side_effect=lambda: self.clock))
        h, s = self.host, self.server
        self.proof = secrets.token_hex(32)
        cfg = dict(json.loads(h.config.read_text()), learning_proof=self.proof)
        h.config.write_text(json.dumps(cfg))
        h.api = Recall(h.config)
        h.marker = delivery._location(h.api)
        s.enable()
        with s.store.db(True) as db:
            learn_store.pin(db, ("test", "a"), s.codex["id"], self.proof)
        self.headers_only, self.uploads = 0, []
        h.send.side_effect = self.forward

    def forward(self, path, body=None, **kwargs):
        s = self.server
        if path == "learning/status":
            self.assertIsNone(body)
            self.headers_only += 1
            return learn_store.status(s.store, s.codex, self.proof)
        self.assertEqual(path, "learning")
        self.uploads.append(body)
        return learn_store.enqueue(s.queue, s.codex, learn_store.Delivery(**body), self.proof)

    def record(self, uid="turn", phrase=cases.PIN):
        self.assertTrue(delivery.prompt(self.host.api, "session", uid, "root", phrase))

    def test_offline_retries_status_only_and_drops_when_disabled(self):
        self.record()
        self.host.send.side_effect = OSError("offline")
        self.assertEqual(delivery.flush(self.host.api), 1)
        self.assertTrue(self.host.jobs())
        self.assertEqual(self.host.send.call_args.args, ("learning/status",))
        self.server.setup_mode(False)
        self.clock += 5
        self.host.send.side_effect = self.forward
        self.assertFalse(delivery.flush(self.host.api))
        self.assertEqual(self.headers_only, 1)
        self.assertFalse(self.uploads or self.host.jobs())

    def test_same_second_old_stop_is_private_first_new_turn_applies(self):
        s, h = self.server, self.host
        self.clock += .15
        s.setup_mode(False)
        self.clock += .15
        delivery.prompt(h.api, "session", "old", "root", cases.ACTIVE)
        self.clock += .15
        s.setup_mode()
        self.clock += .15
        delivery.stop(h.api, "session", "old", "root", "已完成。")
        self.record("new")
        self.assertEqual(len(h.jobs()), 2)
        self.clock += .10
        delivery.flush(h.api)
        self.assertEqual(self.headers_only, 1)
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(self.uploads[0]["items"][0]["snippet"], cases.PIN)
        self.assertTrue(self.uploads[0]["epoch"])
        self.assertTrue(learn_worker.batch(s.queue, False))
        self.assertEqual(s.overview()["items"][0]["status"], "added")
        self.assertNotIn("epoch", learn_store.status(s.store, s.codex, None))

    def test_pause_during_authorization_cannot_send_candidate(self):
        def paused(*args, **kw):
            answer = self.forward(*args, **kw)
            self.assertTrue(turn_consent.pause(self.host.api, "codex", "session"))
            return answer
        self.record()
        self.host.send.side_effect = paused
        self.assertEqual(delivery.flush(self.host.api), 0)
        self.assertFalse(self.uploads or self.host.jobs())

    def test_explicit_only_filters_on_device_before_upload(self):
        s, h = self.server, self.host
        s.setup_mode(True, "explicit")
        self.clock += 2
        delivery.prompt(h.api, "session", "first", "root", cases.ACTIVE)
        delivery.stop(h.api, "session", "first", "root", "已完成。")
        self.record("second")
        delivery.flush(h.api)
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(self.uploads[0]["items"], [dict(origin="user", snippet=cases.PIN)])
        self.assertFalse(h.jobs())

    def test_invalid_grant_and_replayed_epoch_do_not_advance_a_job(self):
        self.record()
        self.host.send.return_value = dict(enabled=True, verified=True, bound=True, paused=False,
            policy="balanced", channel="codex", epoch="x" * 32, elapsed_ms=15000)
        self.host.send.side_effect = None
        self.assertEqual(delivery.flush(self.host.api), 1)
        self.assertEqual(self.host.send.call_count, 1)
        self.assertTrue(self.host.jobs())
        self.clock += 2
        self.server.bind(self.server.codex, False)
        self.clock += 1
        self.server.bind(self.server.codex)
        self.clock += 2
        self.host.send.side_effect = self.forward
        self.assertFalse(delivery.flush(self.host.api))
        self.assertFalse(self.uploads or self.host.jobs())
