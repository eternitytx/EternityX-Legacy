"""Synthetic paired hosts. Policy decisions are explicit inputs, no external services."""

import time
from unittest import TestCase
from unittest.mock import patch

import automation_policy
import learn_store
import learn_worker
import test_learning_store as fixture


class ManagedCapture(TestCase):
    setUp = fixture.LearningTests.setUp
    for method in ("key", "change", "overview", "setup_mode", "bind", "enable", "payload"):
        locals()[method] = getattr(fixture.LearningTests, method)

    def pair(self):
        self.enable()
        self.mode = "local"
        self.generation = 1
        self.enterContext(patch.object(automation_policy, "mode", lambda *_: self.mode))
        self.enterContext(patch.object(automation_policy, "generation", lambda *_: self.generation))
        self.enterContext(patch.object(automation_policy, "allows",
            lambda db, who, operation, **kw: self.mode != "paused" and operation == "learn"))
        self.proof = "8" * 64
        with self.store.db(True) as db:
            learn_store.pin(db, ("test", "a"), self.hermes["id"], self.proof)

    def test_installed_origin_and_action_follow_every_revision(self):
        self.pair()
        self.assertFalse(learn_store.status(self.store, self.codex, None)["enabled"])
        self.assertTrue(learn_store.status(self.store, self.hermes, self.proof)["enabled"])
        event = self.payload(fixture.ACTIVE, self.hermes)
        self.assertEqual(learn_store.enqueue(self.queue, self.hermes, event)["status"], "disabled")
        with patch.object(self.store, "_write_revision", wraps=self.store._write_revision) as save:
            for state in ("queued", "duplicate"):
                self.assertEqual(learn_store.enqueue(self.queue, self.hermes, event, self.proof)["status"], state)
            learn_worker.batch(self.queue, False)
            changed, = self.overview()["items"]
            self.assertIn("甲机", self.store.read(self.codex, changed["note"])["body"])
            for op in ("undo", "restore"):
                self.change(op, ids=[changed["id"]])
            self.assertEqual([c.args[1]["learning_action"] for c in save.call_args_list], ["add", "undo", "restore"])
            for call in save.call_args_list:
                actor = call.args[1]
                self.assertNotIn("id", actor)
                self.assertEqual(actor["learning_event"], changed["id"])
                self.assertEqual(actor["learning_client"], self.hermes["id"])
                self.assertEqual(actor["learning_occurred"], event.occurred_at)

    def test_relayed_preference_never_adds_a_second_vote(self):
        self.enable()
        now = int(time.time())
        with self.store.db(True) as db:
            db.execute("UPDATE learn_settings SET since=0")
            db.execute("UPDATE learn_clients SET since=0")
        for client, delta, event_id in ((self.codex, 500, "1"), (self.hermes, 300, "1"),
                                        (self.codex, 5, "2"), (self.hermes, 4, "3")):
            event = self.payload("请用中文回答。", client, event_id=event_id * 64, occurred_at=now - delta)
            self.assertEqual(learn_store.enqueue(self.queue, client, event)["accepted"], 1)
            learn_worker.batch(self.queue, False)
            self.assertFalse(self.store.search(self.codex, "中文"))

    def test_pause_and_generation_change_block_late_writes(self):
        self.pair()
        event = self.payload(fixture.PIN, self.hermes, occurred_at=int(time.time()))
        self.mode = "paused"
        self.assertFalse(learn_store.status(self.store, self.hermes, self.proof)["enabled"])
        self.assertEqual(learn_store.enqueue(self.queue, self.hermes, event, self.proof)["accepted"], 0)
        self.mode = "local"
        self.assertEqual(learn_store.enqueue(self.queue, self.hermes, event, self.proof)["accepted"], 1)
        self.generation += 1
        self.assertTrue(learn_worker.batch(self.queue, False))
        self.assertFalse(self.store.search(self.codex, "默认语言"))
        self.assertEqual(self.overview()["items"][0]["evidence"], "")
