"""Synthetic private, revision-bound fixtures for the optional project projection."""
import unittest
from unittest.mock import patch

import project_discovery
from test_retrieval_v2 import RetrievalFixture


def point(note, branch="work", **extra):
    value = dict(id=note["id"], revision=note["revision"], text=note["body"],
                 branch=branch, stage="unknown", certainty="confirmed")
    return {**value, **extra}


class Continuation(RetrievalFixture):
    def setUp(self):
        super().setUp()
        self.decision = self.milestone("试点", "决定在北岸试点。", "decided", branch="work")
        self.tested = self.milestone("进展", "测试通过。", "tested", branch="work")
        self.blocker = self.milestone("阻塞", "阻塞原因是水位偏高。", "unknown", branch="work")
        self.todo = self.milestone("下一步", "下一步复测西岸水位。", "unknown", branch="work")
        self.roles = dict(progress=[point(self.tested, stage="tested")],
                          blockers=[point(self.blocker)], todos=[point(self.todo)])
        self.discover = self.enterContext(patch.object(project_discovery, "handover", create=True,
                                                       return_value=self.roles))

    def test_resume_across_clients_and_question_specific_priority(self):
        result = self.store.context(self.codex, "继续潮汐", branch="work")
        expected = [self.decision, self.tested, self.blocker, self.todo]
        self.assertEqual([i["id"] for i in result["items"]], [n["id"] for n in expected])
        self.assertEqual(self.discover.call_args.kwargs, {"branch": "work"})
        for query, target in [("下一步呢？", self.todo), ("阻塞呢？", self.blocker), ("进度呢？", self.tested)]:
            with self.subTest(query=query):
                items = self.store.context(self.hermes, query, 1)["items"]
                self.assertEqual([n["id"] for n in items], [target["id"]])
        self.discover.reset_mock()
        self.assertIn("尚无上线证据", self.store.context(self.codex, "上线了吗？")["text"])
        self.discover.assert_not_called()

    def test_explicit_handoff_counts_only_present_quotes(self):
        for budget in (512, 900, 1800):
            result = self.hand(branch="work", budget=budget)
            self.assertLessEqual(len(result["text"]), budget)
            for key, note in zip(("progress", "blockers", "todos"), (self.tested, self.blocker, self.todo)):
                i = result["continuation"][key]
                if i:
                    item = result["items"][i-1]
                    self.assertEqual((item["id"], item["revision"], item["excerpt"]),
                                     (note["id"], note["revision"], note["body"]))
                else:
                    self.assertLess(budget, 1800)
                    self.assertIn("本包无证据", result["text"])
        self.assertIn("上一阶段见第", result["text"])
        self.assertEqual(result["release"], "unknown")

    def test_revoked_stale_foreign_and_mismatched_points_do_not_supply_roles(self):
        other = self.milestone("另一分支", "另一分支已测试。", "tested", branch="prod")
        foreign = self.milestone("其他主题", "其他主题已测试。", "tested", branch="work", topic="北风")
        self.roles["progress"] = [point(other), point(foreign), point(self.tested, branch="prod")]
        self.roles["blockers"] = [point(self.blocker, revision=2)]
        self.roles["todos"] = [point(self.todo, text="编造的下一步")]
        result = self.hand(branch="work")
        self.assertFalse(any(result["continuation"].values()))
        for note in (other, foreign, self.blocker, self.todo):
            self.assertNotIn(note["id"], result["text"])
        self.roles["todos"] = [point(self.todo)]
        self.save("撤回", "已撤回。", id=self.todo["id"], revision=1, status="archived")
        self.assertNotIn(self.todo["id"], self.hand(branch="work")["text"])
        self.assertNotIn(self.todo["id"], self.store.context(self.codex, "继续潮汐", branch="work")["text"])

    def test_missing_dependency_and_conflicts(self):
        self.roles["conflicts"] = [dict(left=self.todo["id"], right=self.blocker["id"])]
        result = self.hand(branch="work")
        self.assertIsNone(result["continuation"]["todos"])
        self.assertIsNone(result["continuation"]["blockers"])
        with patch.object(project_discovery, "handover", None):
            legacy = self.hand(branch="work")
            self.assertNotIn("continuation", legacy)
            self.assertCountEqual([item["stage"] for item in legacy["items"]],
                                  ["decided", "tested", "unknown", "unknown"])

    def test_long_receipt_preserves_full_last_paragraph_and_late_condition(self):
        quote = "下一步校准水尺。"
        paragraph = quote + "仅在退潮后执行。"
        record = dict(topic="潮汐", branch="work", stage="unknown", evidence="水尺记录")
        long = self.save("水尺", "分区记录。" * 150 + "\n\n" + paragraph, record=record)
        self.roles["todos"] = [point(long, text=quote)]
        self.store.context(self.codex, "继续潮汐", branch="work")
        asked = self.store.context(self.hermes, "下一步呢？", 1)
        self.assertEqual(asked["items"][0]["content"], "…" + paragraph)
        result = self.hand(branch="work")
        self.assertEqual(result["items"][result["continuation"]["todos"]-1]["excerpt"], "…" + paragraph)
        revised = self.save("水尺", long["body"] + "\n\n更正，取消校准。", record=record,
                                 id=long["id"], revision=1)
        self.roles["todos"] = [point(revised, text=quote)]
        self.assertIsNone(self.hand(branch="work")["continuation"]["todos"])
        self.assertNotIn(long["id"], self.store.context(self.codex, "继续潮汐", branch="work")["text"])


class FormalBackground(RetrievalFixture):
    def test_current_background_has_no_release_credit_or_access_to_other_scopes(self):
        note = self.save("正式说明", "北岸观测资料。", record=dict(topic="潮汐"))
        self.milestone("撤回", "生产已撤回。", "unknown")
        self.milestone("拒绝", "尚未上线。", "unknown")
        self.milestone("他处", "在另一处。", "unknown", branch="beta")
        self.milestone("计划", "计划上线。", "released")
        data = self.hand()
        self.assertEqual([(i["id"], i["stage"]) for i in data["items"]], [(note["id"], "unknown")])
        self.assertEqual(data["release"], "unknown")
        self.assertFalse(self.hand(focus="上线了吗")["items"])
        self.save("更新", "已归档。", id=note["id"], revision=1, status="archived")
        self.assertFalse(self.hand()["items"])


@unittest.skipUnless(hasattr(project_discovery, "handover"), "requires 01 projection")
class IntegratedContinuation(RetrievalFixture):
    def test_first_screen_bound_to_current_formal_sources(self):
        notes = [
            self.milestone("回归", "回归测试通过。", "tested"),
            self.milestone("阻塞", "阻塞原因是水位偏高。", "unknown"),
            self.milestone("下一步", "下一步复测水位。", "unknown"),
        ]
        self.save("正式背景", "东岸观测。", record=dict(topic="潮汐"))
        result = self.hand(limit=3)
        self.assertEqual(result["continuation"], dict(progress=1, blockers=2, todos=3))
        self.assertEqual([item["id"] for item in result["items"]], [note["id"] for note in notes])
        self.assertIn("尚无上线证据", result["text"])
        auto = self.store.context(self.codex, "继续潮汐", 3)
        self.assertEqual([item["id"] for item in auto["items"]], [note["id"] for note in notes])
        self.assertEqual(self.store.context(self.hermes, "下一步呢？", 1)["items"][0]["id"], notes[2]["id"])

    def test_relation_receipts_keep_deployment_and_plan_separate(self):
        host = self.save("东机", "北岸设备。", kind="entity")
        for name, verb, kind in (("观测服务", "已部署在", "deployed_on"), ("测绘服务", "计划部署到", "planned_on")):
            service = self.save(name, "潮汐组件。", kind="entity")
            body = name + verb + "东机。"
            note = self.save("环境", body, kind="fact", related=[service["id"], host["id"]],
                             record=dict(topic="潮汐"))
            with self.store.db() as db:
                data = project_discovery.handover(db, self.hermes, self.store.encoder, "潮汐", branch="")
            edge, = [r for r in data["relations"] if r["note"] == note["id"] and r["kind"] != "related"]
            self.assertEqual((edge["kind"], edge["source"], edge["target"]), (kind, service["id"], host["id"]))
            packet = self.hand()
            item, = [i for i in packet["items"] if i["id"] == edge["note"]]
            self.assertEqual((item["revision"], item["excerpt"], item["stage"]), (edge["revision"], body, "unknown"))
            self.assertIn(edge["evidence"], item["excerpt"])
            self.assertEqual(packet["release"], "unknown")
            self.assertFalse(self.hand(focus="上线了吗")["items"])


class MixedReceipts(RetrievalFixture):
    def setUp(self):
        super().setUp()
        self.old = "下一步整理旧样本。"
        self.done = "北侧样本已整理完成。"
        self.todo = "下一步测量南侧水深。"
        self.blocker = "阻塞原因是缺少测量船。"
        self.note = self.milestone("采样记录", self.old + self.done + self.todo + self.blocker, "unknown")
        self.roles = {key: [point(self.note, "", text=text)] for key, text in (
            ("progress", self.done), ("todos", self.todo), ("blockers", self.blocker), ("changes", self.old))}
        self.enterContext(patch.object(project_discovery, "handover", return_value=self.roles, create=True))

    def test_each_question_only_receives_bound_text(self):
        self.milestone("工程选择", "决定沿岸测量。", "decided")
        self.store.context(self.codex, "继续潮汐")
        for query, expected in (("下一步呢？", self.todo), ("阻塞呢？", self.blocker), ("进度呢？", self.done)):
            packet = self.store.context(self.hermes, query)
            self.assertEqual([item["content"].strip("…") for item in packet["items"]], [expected])
            self.assertNotIn(self.old, packet["text"])
            hand = self.hand(focus=query)
            self.assertEqual([item["excerpt"].strip("…") for item in hand["items"]], [expected])
            self.assertNotIn(self.old, hand["text"])
        self.roles["todos"].clear()
        self.assertFalse(self.store.context(self.hermes, "下一步呢？")["items"])
        self.assertFalse(self.hand(focus="下一步")["items"])
        self.assertIsNone(self.hand()["continuation"]["todos"])

    def test_one_reference_separate_fields_no_resurrected_history(self):
        result = self.hand()
        self.assertEqual(result["continuation"], dict(progress=1, blockers=1, todos=1))
        item, = result["items"]
        self.assertEqual(item["stage"], "unknown")
        self.assertEqual(item["id"], self.note["id"])
        self.assertEqual(item["revision"], 1)
        self.assertNotIn(self.old, result["text"])
        self.assertEqual(item["role_excerpts"], dict(progress=self.done, blockers=self.blocker, todos=self.todo))
        self.assertEqual(item["certainty"], "reported")
        for budget in (512, 640):
            limited = self.hand(budget=budget)
            self.assertLessEqual(len(limited["text"]), budget)
            self.assertNotIn(self.old, limited["text"])
            for key, quote in (("progress", self.done), ("todos", self.todo), ("blockers", self.blocker)):
                pos = limited["continuation"][key]
                if pos:
                    hit = limited["items"][pos-1]
                    self.assertEqual(hit.get("role_excerpts", {}).get(key, hit.get("excerpt", "").strip("…")), quote)
