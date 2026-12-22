"""Real worker, synthetic receipts and provider, constrained to three calls."""
import json
import unittest

import agent_models
import agent_policy
import review_journal
import test_private_review
from test_agent_pipeline import USAGE


class Loop(unittest.TestCase):
    def test_observe_then_search_then_commit(self):
        h = test_private_review.Review()
        self.addCleanup(h.doCleanups)
        h.setUp()
        p = h.lab.receipt(body="按品牌筛选。")
        with h.store.db(True) as db:
            settings = agent_policy.read(db, h.who).model_copy(update={"rounds": 3})
            db.execute("INSERT OR REPLACE INTO agent_settings VALUES(?,?,?,?)",
                       (*h.who, settings.model_dump_json(), "2026-01-01"))
        calls = []
        h.vote("accept", "explicit")
        decide = h.lab.call.side_effect

        def respond(provider, model, msg):
            data = json.loads(msg["text"])
            calls.append(data)
            if len(calls) == 3:
                return decide(provider, model, msg)
            tool = "inspect_turn" if len(calls) == 1 else "search_history"
            return agent_models.Reply(dict(tool=tool, focus="C2", goal="support"), USAGE, model.model)

        h.lab.call.side_effect = respond
        self.assertTrue(h.deliver(p))
        self.assertEqual(h.status(p)["state"], "active", h.status(p))
        self.assertNotIn("user", calls[0]["user_context"][0])
        self.assertEqual(calls[1]["steps"][0]["tool"], "inspect_turn")
        self.assertEqual(len(calls[2]["investigation"]), 2)
        with h.store.db() as db:
            self.assertEqual([s["tool"] for s in review_journal.trace(db, h.who, p["id"])],
                             ["inspect_turn", "search_history", "verified"])
            self.assertEqual(db.execute("SELECT count(*) FROM agent_ledger WHERE status='ok'").fetchone()[0], 3)
