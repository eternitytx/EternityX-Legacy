"""Daily planning through actual Store/Queue/Studio with synthetic evidence only."""
from datetime import datetime
import json
from unittest import TestCase

import agent_models
import agent_policy
import agent_queue
import agent_tools
import astra_daily as daily
import astra_full
import automation_api as api
import automation_existing
import history_review
import managed_learning as managed
import snapshots
import test_managed_learning as fixtures
import test_history_document as historical


def at(hour, day=17):
    return int(datetime(2026, 12, day, hour, 0, tzinfo=agent_policy.SHANGHAI).timestamp())


class Daily(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "reply"):
        locals()[name] = getattr(fixtures.ManagedLearning, name)

    def configure(self, enabled=True, hour=3, now=None):
        with self.store.db(True) as db:
            daily.configure(db, self.who, self.queue, enabled=enabled, hour=hour, now=now or at(1))

    def run_until_idle(self, now):
        for _ in range(8):
            if not daily.tick(self.queue, now=now):
                return
        self.fail("day did not finish")

    def info(self):
        with self.store.db() as db:
            return daily.overview(db, self.who, self.queue)

    def pair(self):
        self.mode("managed")
        self.save("周报导出规范", "周报导出需要保留原始编号和统计周期。")
        self.save("周报导出流程", "周报导出需要核对统计周期并保留原始编号。")

    def approve(self, provider, model, message):
        self.assertEqual(provider, "astra")
        self.assertEqual(model.model, agent_tools.ASTRA)
        data = json.loads(message["text"])
        self.assertEqual(len(data), 2)
        self.assertTrue(all(set(r)=={"source","body"} for r in data))
        self.assertNotIn("synthetic", message["text"])
        return agent_models.Reply({"choice":"related"}, fixtures.USAGE, model.model)

    def test_calendar_delivery_cross_restart_no_repeat_and_review(self):
        self.pair()
        self.assertFalse(self.info()["enabled"])
        self.configure()
        self.assertEqual(self.info()["next"], at(3))
        self.assertFalse(daily.tick(self.queue, now=at(2)))
        self.run_until_idle(at(3))
        recent, = self.info()["recent"]
        self.assertEqual((recent["scanned"], recent["eligible"], recent["jobs"]), (2,2,1))
        self.call.assert_not_called()
        self.call.side_effect = self.approve
        self.assertTrue(managed.batch(self.queue, True))
        self.assertEqual(self.info()["recent"][0]["tokens"], fixtures.USAGE["total_tokens"])
        self.queue = agent_queue.Queue(self.store, None, providers=fixtures.PROVIDERS)
        self.configure(hour=4, now=at(5))
        self.assertEqual(self.info()["next"], at(4, 18))
        self.run_until_idle(at(20))
        self.run_until_idle(at(18, 20))
        today, earlier = self.info()["recent"]
        self.assertEqual((today["day"],today["jobs"],today["changed"]), ("2026-12-20",0,0))
        self.assertEqual(earlier["states"], {"pending":1})
        self.assertFalse(managed.batch(self.queue, True))
        self.assertEqual(self.call.call_count, 1)
        with self.store.db(True) as db:
            self.assertFalse(daily.overview(db, ("lab","b"), self.queue)["recent"])
            suggestion, = managed.suggestions(db, self.who, self.queue)["items"]
            self.assertEqual(suggestion["trigger"], "daily")
            first = managed.suggestions(db, self.who, self.queue, limit=1, first_page=True)
            self.assertEqual(first["items"], [suggestion])
            self.assertTrue(first["partial"])
            self.assertIsNone(first["counts"])
            self.assertIsNone(first["total"])
            self.assertEqual(managed.suggestions(db, self.who, self.queue)["total"], 1)
            for op in ("accept","undo"):
                managed.review(db, self.who, self.queue, suggestion["job"], op)
        snapshots.backup(self.store, self.store.root / "portable")

    def test_pause_before_dispatch_and_permission_required(self):
        self.pair()
        self.configure()
        self.run_until_idle(at(8))
        self.mode("local")
        self.assertFalse(self.info()["active"])
        with self.assertRaises(ValueError):
            self.configure()
        self.assertFalse(managed.batch(self.queue, True))
        self.call.assert_not_called()

    def test_studio_scope_disable_while_inflight_keeps_only_billing(self):
        self.pair()
        def toggle(enabled):
            page = api.manage(self.queue, self.admin, api.Overview(op="overview"))
            cmd = api.Daily(op="astra_daily", generation=page["generation"], consent=True,
                            settings_version=page["settings_version"], enabled=enabled, hour=0)
            with self.assertRaises(PermissionError):
                api.manage(self.queue, self.writer, cmd)
            api.manage(self.queue, self.admin, cmd)
        toggle(True)
        self.run_until_idle(self.info()["next"]+120)
        def late(*args):
            toggle(False)
            return self.approve(*args)
        self.call.side_effect = late
        self.assertTrue(managed.batch(self.queue, True))
        self.assertFalse(self.info()["enabled"])
        first, = self.info()["recent"]
        self.assertEqual(first["states"], {"cancelled":1})
        self.assertEqual(first["calls"], 1)
        self.assertEqual(first["tokens"], fixtures.USAGE["total_tokens"])

    def test_unknown_charge_not_retried_or_forwarded(self):
        self.pair()
        self.configure()
        self.run_until_idle(at(8))
        self.call.side_effect = agent_models.CallError("model", transport="network")
        self.assertTrue(managed.batch(self.queue, True))
        self.run_until_idle(at(12,18))
        self.assertFalse(managed.batch(self.queue, True))
        self.assertEqual(self.call.call_count,1)
        self.assertEqual(self.info()["recent"][1]["unknown"], 1)

    def test_live_revocation_blocks_reserved_pair(self):
        self.pair()
        self.configure()
        self.run_until_idle(at(7))
        with self.store.db(True) as db:
            db.execute("UPDATE learn_installations SET paused=1")
        managed.batch(self.queue, True)
        self.assertEqual(self.info()["recent"][0]["states"], {"stale":1})
        self.call.assert_not_called()

    def test_unexamined_single_revision_and_private_exception(self):
        self.mode("managed")
        self.save("月报归档", "月报归档需要保留原始编号。")
        private = self.save("重要事项", "只在本机保留此处文字。")
        with self.store.db(True) as db:
            db.execute("INSERT INTO agent_private VALUES(?,?,?)", (*self.who,private["id"]))
        self.configure()
        self.run_until_idle(at(5))
        self.call.side_effect = lambda provider, model, msg: agent_models.Reply(
            {"proposals":[]}, fixtures.USAGE, model.model)
        self.assertTrue(managed.batch(self.queue, True))
        provider, model, msg = self.call.call_args.args
        self.assertEqual((provider, model.model), ("astra", agent_tools.ASTRA))
        self.assertNotIn("重要事项", msg["text"])
        self.assertIn("月报归档", msg["text"])
        self.run_until_idle(at(5,18))
        self.assertFalse(managed.batch(self.queue, True))
        self.assertEqual(self.info()["recent"][1]["states"], {"done":1})


class Documents(TestCase):
    for name in ("setUp", "who", "proof", "mode", "save", "key", "capture", "view", "process",
                 "read", "reply", "insert_history"):
        locals()[name] = getattr(historical.Incremental, name)
    run_until_idle, info, configure, approve = Daily.run_until_idle, Daily.info, Daily.configure, Daily.approve

    def test_explicit_full_read_with_masked_history(self):
        import daily_full
        self.mode("managed")
        self.insert_history("质检报告需核对统计周期和销售编号。\n口令：synthetic")
        self.insert_history("质检报告需按统计周期核实销售编号。")
        with self.store.db(True) as db:
            automation_existing.bind(db,self.who,1,automation_existing.verified(db,self.who))
        self.process()
        self.configure()
        with self.store.db(True) as db:
            daily_full.authorize(db,self.who,self.queue,now=at(4))
        self.run_until_idle(at(5))
        self.call.side_effect=lambda p,m,msg: agent_models.Reply({"pairs":[]},{},m.model)
        self.assertTrue(managed.batch(self.queue,True))
        wire = self.call.call_args.args[2]["text"]
        self.assertNotIn("synthetic",wire)
        self.assertIn("核对统计周期",wire)
        self.assertIn("核实销售编号",wire)
        report = self.info()["recent"][0]["full"]
        self.assertEqual(report["delivered"],2)
        self.assertGreater(report["masked"],0)

    def test_standing_evidence_only_no_owner_grant_reuse(self):
        self.mode("managed")
        first = self.insert_history("质检报告需核对统计周期和销售编号。\n口令：synthetic")
        self.insert_history("质检报告需按统计周期核实销售编号。")
        once = self.insert_history("质检报告单次复核统计周期和销售编号。")
        with self.store.db(True) as db:
            automation_existing.bind(db, self.who, 1, automation_existing.verified(db, self.who))
        self.process()
        def confirmed(*args):
            result = self.reply(*args)
            for item in result.item.values():
                item["period"] = "持续有效"
            return result
        self.call.side_effect = confirmed
        with self.store.db(True) as db:
            plan = astra_full.owner_plan(db, self.who, self.queue)
            plan["pending"] = [item for item in plan["pending"] if item[0][0][0] == once]
            self.assertEqual(astra_full.authorize_owner(db,self.who,plan,approved_digest=history_review.digest(plan)),1)
            gen, groups, _ = astra_full.prepare(db, self.who, self.queue, documents=True)
            self.assertEqual(astra_full.enqueue(db,self.who,gen,groups),2)
        while astra_full.batch(self.queue):
            pass
        self.configure()
        self.run_until_idle(at(5))
        result, = self.info()["recent"]
        self.assertEqual((result["scanned"],result["eligible"],result["jobs"]), (3,2,1))
        self.assertEqual(result["one_time"], 1)
        self.call.side_effect = self.approve
        self.assertTrue(managed.batch(self.queue, True))
        self.assertEqual(self.info()["recent"][0]["states"], {"pending":1})
        with self.store.db(True) as db:
            self.assertEqual(managed.suggestions(db,self.who,self.queue)["total"],1)
            db.execute("DELETE FROM automation_existing WHERE note=?", (first,))
            self.assertFalse(managed.suggestions(db,self.who,self.queue)["items"])
