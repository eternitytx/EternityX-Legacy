"""Closed decision protocol and real ledger on synthetic training counts only."""
import json
import sqlite3
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import agent_ledger
import agent_models
import agent_policy
from agent_config import ASTRA_MODEL, ASTRA_URL
from assist import Assistant
import retrieval_brain as brain


WHO = ("trial-space", "sample-owner")
CURRENT = dict(weight=1., flash="standard")
ROW = dict(n=12, before=8, after=10, regressions=0, unsafe=0, saved_before=3, saved_after=3)
TRAIN = {"w110": ROW, "anchor": dict(ROW, after=8, saved_after=6)}
FEEDBACK = dict(reads=6, new=3, prior_absent=1, timeout=1, focus="rewrite")
USAGE = dict(input_tokens=220, output_tokens=35, total_tokens=255)


class RetrievalBrain(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript("CREATE TABLE members(project,user); CREATE TABLE agent_jobs(id);"
                              + agent_ledger.SCHEMA + agent_policy.SCHEMA)
        self.model = Assistant(ASTRA_URL, ASTRA_MODEL, "not-a-live-key")
        self.queue = SimpleNamespace(stop=Event(), providers_for=lambda who: {"astra": self.model} if who == WHO else {})
        self.send = self.enterContext(patch.object(agent_models, "complete"))

    def reserve(self, job="trial"):
        with self.db:
            return brain.reserve(self.db, self.queue, WHO, job, CURRENT, TRAIN, FEEDBACK)

    def test_training_only_and_either_path_or_keep(self):
        for option in ("w110", "anchor", "keep"):
            req = self.reserve("trial_" + option)
            self.assertFalse(self.db.in_transaction)
            wire = agent_models.payload("astra", self.model.model, req.payload)
            self.assertFalse(wire["store"])
            self.assertEqual(wire["tools"], [])
            self.assertNotIn(WHO[1], repr(wire))
            self.assertNotIn(req.job, repr(wire))
            self.assertEqual(json.loads(wire["input"][1]["content"]),
                             dict(current=CURRENT, training=TRAIN, feedback=FEEDBACK))
            schema = wire["text"]["format"]["schema"]
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["properties"]["choice"]["enum"]), {"keep", *TRAIN})
            self.send.return_value = agent_models.Reply({"choice": option}, USAGE, ASTRA_MODEL)
            result = brain.decide(req)
            self.send.assert_called_with("astra", self.model, req.payload)
            self.assertEqual(brain.finish(self.db, req, result, current=True), ("ok", option))
            self.assertEqual(agent_policy.steps(self.db, WHO, req.job)[0]["usage"], USAGE)
            with self.assertRaises(agent_ledger.BudgetExceeded):
                self.reserve(req.job)

    def test_holdout_extra_text_bad_counts_and_non_improvements_are_rejected_before_admission(self):
        for updates in (dict(training={}), dict(training={"standard": ROW}), dict(training={"w100": ROW}),
                        dict(current=dict(CURRENT, flash="sample-private")), dict(feedback={"focus": "free text"}),
                        dict(feedback={"reads": "private"}), dict(feedback={"holdout": 1}),
                        *(dict(training={"anchor": dict(ROW, **delta)}) for delta in (
                            dict(note=2), dict(holdout=2), dict(unsafe=1), dict(regressions=1), dict(n=0),
                            dict(after=8), dict(after=7, saved_after=5), dict(after=True), dict(after=13)))):
            opts = dict(current=CURRENT, training=TRAIN, feedback=FEEDBACK) | updates
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                brain.reserve(self.db, self.queue, WHO, "bad", **opts)
        self.queue.stop.set()
        with self.assertRaises(PermissionError):
            self.reserve()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM agent_ledger").fetchone()[0], 0)
        self.send.assert_not_called()

    def test_only_offered_choice_from_bound_astra_can_be_used(self):
        for i, (item, actual) in enumerate([({"choice": "anchor"}, "not-astra"),
                                           ({"choice": "w90"}, ASTRA_MODEL),
                                           ({"choice": ["anchor", "w110"]}, ASTRA_MODEL),
                                           ({"choice": "anchor", "prompt": "do more"}, ASTRA_MODEL)]):
            req = self.reserve("invalid_" + str(i))
            self.send.return_value = agent_models.Reply(item, USAGE, actual)
            self.assertEqual(brain.finish(self.db, req, brain.decide(req), current=True), ("invalid", "keep"))
            step, = agent_policy.steps(self.db, WHO, req.job)
            self.assertEqual(step["usage"], USAGE)
            self.assertNotIn("not-astra", repr(step))
            self.assertNotIn("do more", repr(step))

    def test_revoked_response_is_accounted_once_and_failure_is_not_zero_cost(self):
        req = self.reserve()
        self.send.return_value = agent_models.Reply({"choice": "w110"}, USAGE, ASTRA_MODEL)
        reply = brain.decide(req)
        self.assertEqual(brain.finish(self.db, req, reply, current=False), ("stale", "keep"))
        self.assertEqual(brain.finish(self.db, req, reply, current=True), ("stale", "keep"))
        self.assertEqual(agent_policy.steps(self.db, WHO, req.job)[0]["usage"], USAGE)
        req = self.reserve("timeout")
        self.send.side_effect = agent_models.CallError("timeout")
        self.assertEqual(brain.finish(self.db, req, brain.decide(req), current=True), ("error", "keep"))
        step, = agent_policy.steps(self.db, WHO, req.job)
        self.assertEqual((step["usage"], step["diagnostic"]), ({}, "timeout"))
        self.assertEqual(self.send.call_count, 2)
