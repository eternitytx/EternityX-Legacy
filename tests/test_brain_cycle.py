"""Real grants, revision handlers, queue, ledger and projections. Synthetic provider replies."""
import json
from unittest import TestCase

import agent_models
import automation_api as api
import brain_loop
import test_curator_cycle as fixture
from test_agent_pipeline import USAGE


class BrainCycle(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "capture", "view", "process", "page"):
        locals()[name] = getattr(fixture.CuratorFlow, name)

    def reply(self, provider, model, message):
        doc = json.loads(message["text"])
        self.assertNotIn("id", doc["rows"][0])
        topic = doc["rows"][0]["topics"].index("销量") + 1
        if provider == "flash":
            self.assertEqual(doc["plan"]["goal"], "theme")
            answer = dict(findings=[dict(kind="theme", source=1, peer=0, topic=topic)])
        elif "findings" in doc:
            answer = dict(decisions=[dict(action="file", source=1, peer=0, topic=doc["findings"][0]["topic"])])
        else:
            answer = dict(action="expand", goal="theme", focus=1)
        return agent_models.Reply(answer, USAGE, model.model)

    def prepare(self):
        self.mode("managed")
        self.capture("记住，我习惯在周报中保留销量和报表。")
        self.process()

    def test_whole_cycle(self):
        self.prepare()
        for _ in range(3):
            self.assertTrue(brain_loop.batch(self.queue), self.view()["curator"]["brain"])
        state = self.view()["curator"]["brain"]
        self.assertEqual([call.args[0] for call in self.call.call_args_list], ["astra", "flash", "astra"], state)
        self.assertEqual((state["completed"], state["filed"]), (1, 1), state)
        self.assertEqual(self.page(path=["专题", "销量"])["items"][0]["brain"]["topic"], "销量")
        self.assertEqual(state["recent"][0]["tokens"], 3 * USAGE["total_tokens"])
        self.queue._brain_seen.clear()
        self.process()
        self.assertFalse(brain_loop.batch(self.queue))
        self.mode("local")
        self.assertFalse(self.view()["curator"]["brain"]["enabled"])

    def test_withdrawal_between_steps(self):
        self.prepare()
        self.assertTrue(brain_loop.batch(self.queue))
        with self.store.db(True) as db:
            db.execute("UPDATE learn_installations SET paused=1")
        brain_loop.batch(self.queue)
        self.assertEqual(self.call.call_count, 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT state FROM brain_runs").fetchone()[0], "stale")

    def test_invalid_flash_references_never_replayed_or_used(self):
        self.prepare()
        self.assertTrue(brain_loop.batch(self.queue))
        self.call.side_effect = lambda p, m, msg: agent_models.Reply(
            dict(findings=[dict(source=999, topic=1, peer=0, kind="project")]), USAGE, m.model)
        self.assertTrue(brain_loop.batch(self.queue))
        with self.store.db(True) as db:
            brain_loop.recover(db)
        def independent(provider, model, msg):
            self.assertEqual(provider, "astra")
            self.assertNotIn("findings", json.loads(msg["text"]))
            self.assertNotIn("999", msg["text"])
            return agent_models.Reply(dict(decisions=[dict(action="hold", source=1, topic=0, peer=0)]),
                                      USAGE, model.model)
        self.call.side_effect = independent
        self.assertTrue(brain_loop.batch(self.queue))
        self.assertFalse(brain_loop.batch(self.queue))
        row = self.view()["curator"]["brain"]["recent"][0]
        self.assertEqual(row["reason"], "independent")
        self.assertEqual([s["status"] for s in row["steps"]], ["ok", "invalid", "ok"])
