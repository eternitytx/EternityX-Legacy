import json
import unittest

import agent_models
import review_sources
import test_private_review
from test_agent_pipeline import USAGE


class Sources(unittest.TestCase):
    def test_peer_grant_and_live_replay(self):
        h = test_private_review.Review()
        self.addCleanup(h.doCleanups)
        h.setUp()
        first = h.lab.receipt("first", body="品牌筛选按季度汇总。")
        turns = h.lab.turns
        h.vote("accept", "explicit")
        self.assertTrue(h.deliver(first))
        second = h.lab.receipt("next", body="品牌筛选需要季度汇总和地区选项。")
        with h.store.db() as db:
            offered = lambda proof: review_sources.requested(db, h.who, h.lab.queue, [second["id"]], [proof])
            self.assertEqual(offered(second), [first["id"]])
            self.assertEqual(offered(dict(second, workspace="b"*16)), [])
            self.assertEqual(offered(dict(second, topic="其他项目")), [])
            self.assertFalse(review_sources.validate_peer(db,h.who,{},first,[dict(turns[0],text="篡改")]))
        h.lab.queue.review_support = {first["id"]:turns}
        def respond(_, model, msg):
            data = json.loads(msg["text"])
            if "available" in data:
                item = dict(tool="search_history", focus="C2", goal="scope")
            else:
                self.assertEqual(data["user_context"][-1]["ref"], "U2")
                self.assertIn("U2", data["investigation"][0]["result"])
                self.assertNotIn(first["id"], msg["text"])
                item = dict(action="accept", ground="explicit", target="none",
                            C1="ok", U_C1="U1", C2="ok", U_C2="U2")
                with h.store.db(True) as db:
                    db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*h.who,first["id"]))
            return agent_models.Reply(item, USAGE, model.model)
        h.lab.call.side_effect = respond
        self.assertTrue(h.deliver(second))
        self.assertEqual(h.status(second)["outcome"], "revoked", h.status(second))


class ActiveReceipt(unittest.TestCase):
    def test_active_only_as_scoped_evidence(self):
        from mac import draft_receipts as collector
        import test_draft_context
        lab = test_draft_context.Context()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        data = json.loads(lab.ledger.read_text())
        data["events"]["entry"]["status"] = "active"
        lab.ledger.write_text(json.dumps(data))
        self.assertEqual(collector.candidates(data, include_archived=True), {})
        opts = dict(home=lab.home, wanted_ids={"draft"}, delegated=True, include_archived=True)
        self.assertEqual(collector.collect(lab.ledger, {}, **opts)[1], {})
        with self.assertRaises(PermissionError):
            collector.collect(lab.ledger, {}, support_only=True, **opts)
        _, turns = collector.collect(lab.ledger, {}, expected_owner="test", support_only=True, **opts)
        self.assertEqual(len(turns["draft"]), 2)
