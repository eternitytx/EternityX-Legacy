"""Daily project hierarchy using completed synthetic scans and a mock Astra transport."""
import json
import unittest

import agent_models
import agent_policy
import agent_queue
import agent_tools
import astra_decisions
import astra_hierarchy
import astra_register
import project_discovery
import test_astra_register
from memory import new_id
from test_agent_pipeline import PROVIDERS, USAGE


class Hierarchy(unittest.TestCase):
    for name in ("who", "proof", "mode", "save", "key", "configure", "info", "enable",
                 "reply", "delegate", "start", "read"):
        locals()[name] = getattr(test_astra_register.Register, name)

    def setUp(self):
        test_astra_register.Register.setUp(self)
        self.start()
        self.stock = self.archive("库存看板", self.goal, self.progress)
        self.orders = self.archive("订单看板",
            self.save("订单统计", "极光的订单量需要按门店统计。", self.admin),
            self.save("订单汇总", "订单看板已完成各门店的汇总展示。", self.admin))
        self.call.side_effect = self.group

    @staticmethod
    def archive(name, goal, progress):
        refs = [dict(id=n["id"], revision=n["revision"], role=role, branch="", changed=False)
                for n, role in ((goal, "需求"), (progress, "进展"))]
        return dict(identity=new_id(), name=name, branch="", refs=refs)

    def scan(self, day=17, extra=()):
        projects = [self.stock, self.orders, *extra]
        count = sum(len(p["refs"]) for p in projects)
        day = f"2026-12-{day}"
        with self.store.db(True) as db:
            _, grant, generation, consent, _ = astra_register._scope(db, self.who, self.queue)
            db.execute("INSERT INTO astra_daily_books VALUES(?,?,?,?,?,?,'[]')",
                       (*self.who, day, generation, consent, count))
            db.execute("""INSERT INTO astra_project_scans
                (project,owner,grant_id,day,scan,state,scanned,eligible,analyzed,archives)
                VALUES(?,?,?,?,?,'done',?,?,?,?)""",
                (*self.who, grant, day, new_id(), count, count, count, json.dumps(projects)))

    def group(self, provider, model, message):
        projects = json.loads(message["text"])["projects"]
        children = [dict(project=p["ref"], evidence=[p["refs"][0]["ref"]]) for p in projects]
        family = dict(parent="", name="极光运营", children=children)
        return agent_models.Reply(dict(families=[family]), USAGE, model.model)

    def test_daily_family_once_across_restart(self):
        self.scan()
        self.assertTrue(astra_hierarchy.tick(self.queue))
        self.queue = agent_queue.Queue(self.store, None, providers=PROVIDERS)
        self.assertFalse(astra_hierarchy.tick(self.queue))
        self.call.assert_called_once()
        provider, model, message = self.call.call_args.args
        self.assertEqual((provider, model.model), ("astra", agent_tools.ASTRA))
        self.assertEqual(json.loads(message["text"])["phase"], "hierarchy")
        self.assertNotIn(self.stock["identity"], message["text"])
        self.assertNotIn(self.goal["id"], message["text"])
        view = self.read()
        self.assertEqual(view["groups"], [])
        self.assertCountEqual(view["auto_projects"], [self.stock, self.orders])
        family, = view["auto_families"]
        self.assertEqual((family["name"], family["parent"]), ("极光运营", ""))
        self.assertCountEqual(family["children"], [
            dict(identity=p["identity"], evidence=[dict(id=p["refs"][0]["id"], revision=p["refs"][0]["revision"])])
            for p in (self.stock, self.orders)])

    def test_recheck_members_and_evidence_before_send_and_display(self):
        foreign = self.archive("外部门店",
            self.save("门店调度", "橙色门店排班已完成。", self.other),
            self.save("门店预算", "橙色门店预算已核对。", self.other))
        self.scan(extra=[foreign])
        self.assertTrue(astra_hierarchy.tick(self.queue))
        request = json.loads(self.call.call_args.args[2]["text"])
        self.assertCountEqual([p["name"] for p in request["projects"]], ["库存看板", "订单看板"])
        self.assertNotIn("橙色门店", str(request))
        self.assertEqual(len(self.read()["auto_families"]), 1)
        other = self.key("b", "Studio", access="studio")
        with self.store.db(True) as db:
            view = project_discovery.overview(db, other, self.store.encoder, PROVIDERS, queue=self.queue)
            self.assertFalse(view.get("auto_families"))
            agent_policy.protect(db, self.who, agent_policy.Private(
                op="private", note=self.goal["id"], revision=self.goal["revision"], enabled=True))
        view = self.read()
        self.assertEqual(view["auto_projects"], [self.orders])
        self.assertFalse(view["auto_families"])

    def test_failure_keeps_flat_archives(self):
        self.scan()
        previous = self.read()["auto_projects"]
        self.assertEqual(len(previous), 2)
        self.call.side_effect = agent_models.CallError("model")
        self.assertTrue(astra_hierarchy.tick(self.queue))
        self.call.assert_called_once()
        view = self.read()
        self.assertFalse(view["auto_families"])
        self.assertEqual(view["auto_projects"], previous)
        self.assertEqual(view["auto_status"]["state"], "done")

    def test_revocation_during_call_prevents_publication(self):
        self.scan()

        def revoke(*args):
            with self.store.db(True) as db:
                astra_decisions.configure(db, self.who, self.queue, False)
            return self.group(*args)

        self.call.side_effect = revoke
        self.assertTrue(astra_hierarchy.tick(self.queue))
        self.call.assert_called_once()
        self.assertFalse(self.read().get("auto_families"))
