"""Offline R4 projection checks using synthetic Studio and host identities."""
import json
import unittest
from unittest.mock import patch

import evolution
import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class ProjectionTests(DiscoveryFixture):
    def setUp(self):
        super().setUp()
        self.change("enable")
        self.writer = self.key("a", "Codex", "write")

    def evidence(self, branch=""):
        with self.s.db() as db:
            return discovery.evidence(db, self.reader, self.s.encoder, "青枫", branch=branch)

    def links(self):
        return {l["id"]: l for g in self.view()["groups"] for l in g["links"]}

    def revoke(self):
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.writer["id"],))

    def test_confirm_correct_test_then_revoke(self):
        a = self.put("青枫项目", body="我确认青枫项目先在甲机试运行。", kind="decision")
        b = self.put("青枫项目", body="我确认青枫项目先在乙机试运行。", kind="decision",
                     id=a["id"], revision=1)
        test = self.put("青枫项目回归", self.writer, body="青枫项目测试通过，尚未上线。", kind="event")
        discovery.tick(self.s)
        data = self.evidence()
        decision, = data["stages"]["decided"]
        self.assertEqual((decision["revision"], decision["certainty"]), (2, "confirmed"))
        self.assertEqual(data["stages"]["tested"][0]["id"], test["id"])
        self.assertEqual(data["release"], "unknown")
        self.assertFalse(data["stages"]["accepted"])
        self.assertEqual({i["id"] for i in self.hand()["items"]}, {b["id"], test["id"]})
        self.assertNotIn("甲机", self.hand()["text"])
        self.revoke()
        self.assertFalse(self.evidence()["stages"]["tested"])
        self.assertEqual([i["id"] for i in self.hand()["items"]], [b["id"]])
        self.assertNotIn(test["id"], self.links())

    def test_formal_writer_revocation(self):
        self.put("回执", self.writer, kind="event", body="生产已发布",
                 record=dict(topic="青枫", stage="released", evidence="生产发布回执"))
        self.assertEqual(self.hand()["release"], "reported")
        self.revoke()
        self.assertEqual(self.hand()["release"], "unknown")
        self.assertFalse(self.evidence()["items"])

    def test_alias_binding_requires_unlocked_live_anchor(self):
        with patch("memory.stamp", return_value="2025-01-01T00:00:00+00:00"):
            anchor = self.put("青枫项目", self.writer, body="青枫项目简称松果。")
        peer = self.put("松果回归", body="测试通过。")
        discovery.tick(self.s)
        self.change("accept", [peer["id"]])
        self.assertIn(peer["id"], self.hand()["text"])
        with self.s.db(True) as db:
            db.execute("INSERT INTO atlas_entries VALUES(?,?,?,?,?,?,?)",
                       ("space", "a", anchor["id"], 1, "", json.dumps([["node", "N"]]), ""))
            db.execute("INSERT INTO atlas_labels VALUES('space','a','node','N',1)")
        self.assertNotIn(peer["id"], self.links())
        with self.s.db(True) as db:
            db.execute("UPDATE atlas_labels SET locked=0")
        self.assertIn(peer["id"], self.links())
        with self.s.db(True) as db:
            evolution.handle(db, self.admin, dict(op="evolution.layer", id=peer["id"], revision=1, layer="L0"))
        self.assertNotIn(peer["id"], self.hand()["text"])

    def test_branch_name_is_not_a_project_identifier(self):
        self.put("青枫项目", body="分支 feature/sky-kit，已开始复核。")
        peer = self.put("普通记录", body="分支 feature/sky-kit，更新说明。")
        discovery.tick(self.s)
        self.assertNotIn(peer["id"], self.links())

    def test_unverified_rollout_is_not_a_milestone(self):
        for i, (stage, text) in enumerate((
            ("released", "计划部署"), ("released", "部署尚未完成"),
            ("released", "上线状态不确定"), ("released", "预计明天生产部署"),
            ("released", "待上线"), ("released", "测试环境已发布"),
            ("released", "待部署"), ("accepted", "准备验收"),
            ("released", "状态未确定"), ("released", "planned deployment"), ("accepted", "计划验收"), ("accepted", "仅测试通过"),
        )):
            branch = f"work{i}"
            self.put("阶段说明", kind="event", body=text,
                     record=dict(topic="青枫", stage=stage, branch=branch, evidence=text))
            with self.subTest(text=text):
                self.assertFalse(self.evidence(branch)["stages"][stage])
                self.assertEqual(self.hand(branch=branch)["release"], "unknown")

    def test_later_confirmed_milestones_and_retraction(self):
        def milestone(day, stage, statement):
            with patch("memory.stamp", return_value=f"2026-04-{day:02}T08:00:00+00:00"):
                return self.put(statement, body=statement, kind="event",
                                record=dict(topic="青枫", stage=stage, evidence=statement,
                                            certainty="confirmed"))

        milestone(1, "decided", "已决定先在甲机试运行")
        latest = milestone(2, "decided", "决定改在乙机试运行")
        milestone(3, "tested", "回归通过，尚未上线")
        self.assertEqual(self.hand()["release"], "unknown")
        milestone(4, "released", "生产发布成功")
        self.assertEqual(self.hand()["release"], "confirmed")
        self.assertFalse(self.evidence()["stages"]["accepted"])
        milestone(5, "accepted", "本人已验收")
        hand = self.hand()
        self.assertEqual({i["stage"] for i in hand["items"]},
                         {"decided", "tested", "released", "accepted"})
        self.assertEqual([i["id"] for i in hand["items"] if i["stage"] == "decided"], [latest["id"]])
        milestone(6, "released", "生产发布已撤回")
        self.assertEqual(self.hand()["release"], "unknown")

    def test_branch_alias_cannot_redirect_unbranched_resume(self):
        self.put("青枫项目", body="青枫项目简称松果。分支 dev/X。")
        peer = self.put("松果回归", body="分支 dev/X，测试通过。")
        discovery.tick(self.s)
        self.change("accept", [peer["id"]])
        with self.s.db() as db:
            self.assertIsNone(discovery.resolve(db, self.reader, self.s.encoder, "继续松果"))
        self.assertFalse(self.evidence("dev/X")["items"])

    def test_cached_graph_rechecks_origin_before_next_scan(self):
        target = self.put("锚点", self.writer, body="来源内容")
        other = self.put("关联", body="关联内容", related=[target["id"]])
        with self.s.db(True) as db:
            evolution.handle(db, self.admin, dict(op="evolution.scan"))
            self.assertEqual(evolution.neighbors(db, self.reader, [other["id"]]), [target["id"]])
        self.revoke()
        with self.s.db() as db:
            self.assertEqual(evolution.neighbors(db, self.reader, [other["id"]]), [])
            self.assertFalse(evolution.handle(db, self.admin, dict(op="evolution.overview"))["edges"])


class LearningProjectionTests(unittest.TestCase):
    def test_disable_origin_without_disabling_the_other_reader(self):
        import time
        import handoff
        import learn_store
        import learn_worker
        from memory import digest
        from test_managed_learning import ManagedLearning

        t = ManagedLearning()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.mode("local")
        reader = t.key("a", "Codex")
        with t.store.db(True) as db:
            db.execute("INSERT INTO discovery_spaces VALUES (?,?)", t.who)
        message = "我确认星云项目先在甲机试运行。"
        event = learn_store.Delivery(event_id=digest(message), occurred_at=int(time.time()),
                                     channel="hermes", items=[dict(origin="user", snippet=message)])
        learn_store.enqueue(t.queue, t.writer, event, t.proof)
        self.assertTrue(learn_worker.batch(t.queue, False))
        t.drain()
        discovery.tick(t.store)
        request = handoff.Request(topic="星云")
        before, = handoff.collect(t.store, reader, request)["items"]
        self.assertEqual(before["certainty"], "confirmed")
        with t.store.db(True) as db:
            db.execute("UPDATE learn_clients SET enabled=0 WHERE client=?", (t.writer["id"],))
        self.assertFalse(handoff.collect(t.store, reader, request)["items"])
        with t.store.db() as db:
            self.assertFalse(discovery.evidence(db, reader, t.store.encoder, "星云")["items"])
        t.call.assert_not_called()
