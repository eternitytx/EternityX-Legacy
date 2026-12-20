import json
from unittest.mock import patch

import agent_models
import agent_queue
import project_briefs as briefs
import project_discovery as discovery
import test_project_discovery
from test_agent_pipeline import PROVIDERS, USAGE


class BriefTests(test_project_discovery.DiscoveryFixture):
    def test_quoted_digest_permissions_accounting_and_revocation(self):
        queue = agent_queue.Queue(self.s, None, providers=PROVIDERS)
        first, _ = self.seed()
        self.put("青枫项目的对比分析", body="此条不属于项目，仅供复核。")
        discovery.tick(self.s)

        def request(op):
            view = discovery.manage(self.s, self.admin, discovery.Action(op="overview"), PROVIDERS)
            return discovery.manage(self.s, self.admin, discovery.Action(
                op=op, topic="青枫", version=view["version"]), PROVIDERS)

        def respond(provider, model, message):
            self.assertEqual(provider, "astra")
            self.assertNotIn("仅供复核", message["text"])
            parts = json.loads(message["text"])
            self.assertEqual(len(parts), 2)
            self.assertEqual(set(parts[0]), {"title","body","source"})
            item = dict(section="架构", summary="青枫部署方案已核对",
                        source=1, quote=parts[0]["body"])
            return agent_models.Reply(dict(items=[item,dict(item,quote="不存在的原文")]),USAGE,model.model)

        with patch.object(agent_models,"complete",side_effect=respond) as call:
            self.assertFalse(briefs.batch(queue))
            request("brief_on")
            self.assertTrue(briefs.batch(queue))
            self.assertFalse(briefs.batch(queue))
            self.assertEqual(call.call_count,1)
            brief=request("overview")["groups"][0]["brief"]
            self.assertEqual(brief["tokens"],180)
            self.assertEqual(len(brief["items"]),1)
            self.assertIn("ai_summary_unverified",self.hand()["text"])
            self.assertNotIn("ai_summary_unverified",self.hand(self.other)["text"])
            self.change("reject",[first["id"]])
            self.assertNotIn("ai_summary_unverified",self.hand()["text"])
            self.change("reset",[first["id"]])
            request("brief_off")
            self.assertNotIn("ai_summary_unverified",self.hand()["text"])
            self.assertFalse(briefs.batch(queue))

    def test_revoked_in_flight_and_unknown_usage(self):
        queue=agent_queue.Queue(self.s,None,providers=PROVIDERS)
        self.seed()
        discovery.manage(self.s,self.admin,discovery.Action(
            op="brief_on", topic="青枫", version=discovery.manage(
                self.s,self.admin,discovery.Action(op="overview"),PROVIDERS)["version"]),PROVIDERS)

        def cancel(*args):
            self.change("disable")
            raise agent_models.CallError()

        with patch.object(agent_models,"complete",side_effect=cancel):
            self.assertTrue(briefs.batch(queue))
        with self.s.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM project_briefs").fetchone())
            self.assertEqual(tuple(db.execute("SELECT status,total_tokens FROM agent_ledger").fetchone()),
                             ("error",None))
