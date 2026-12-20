"""Verify request-local accounting without persisting questions or hidden records."""

import re
import tempfile
import unittest
from unittest.mock import patch

import agent_ask as ask
from memory import Store
from test_store import Stub


class AskTraceTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.actor = self.client("owner")

    def client(self, name, project="demo"):
        return self.store.auth(self.store.issue(name, project, "Lab", "studio", True))

    def note(self, title, body, *, actor=None, **kw):
        return self.store.save(actor or self.actor, dict(title=title, body=body, **kw))

    def read(self, query, **args):
        response = ask.collect(self.store, self.actor, ask.Request(query=query, **args))
        self.assertEqual(set(response), {"answer", "steps", "sources", "needs_review"})
        steps = response["steps"]
        self.assertEqual(len(steps), 3)
        checked, skipped, passed = map(int, re.search(
            r"共核对 (\d+) 次，排除 (\d+) 次.*通过 (\d+) 次", steps[1]
        ).groups())
        dropped, count, strong, weak = map(int, re.search(
            r"未选 (\d+) 条.*返回 (\d+) 条（直接依据 (\d+)，待核对线索 (\d+)）", steps[2]
        ).groups())
        self.assertEqual(checked, skipped + passed)
        self.assertEqual(skipped, sum(map(int, re.findall(
            r"(?:条件不符|匹配不足|引文不支持|引用受限) (\d+)", steps[1]))))
        self.assertEqual(passed, dropped + count)
        self.assertEqual(count, strong + weak)
        self.assertEqual(count, len(response["sources"]))
        for step in steps:
            self.assertRegex(step, r"\d+\.\d ms")
            self.assertNotIn(query, step)
        return response, "\n".join(steps)

    def test_four_modes_have_identical_permission_boundary_and_balanced_counts(self):
        self.note("芦苇工单 T-16", "T-16 已登记。")
        self.note("芦苇工单 T-18", "T-18 待确认。")
        self.note("芦苇工单 T-16", "T-16 联系 lab@example.invalid")
        self.note("芦苇工单 T-16", "T-16 草稿。", status="draft")
        self.note("芦苇工单 T-16", "T-16 仅供本人阅读。", actor=self.client("other"))
        self.note("芦苇工单 T-16", "T-16 在另一个空间。", actor=self.client("owner", "other"))
        for depth, label in (("fast", "极速"), ("smart", "智能"), ("deep", "深度"),
                             ("explore", "探索"), ("auto", "自动选择")):
            with self.subTest(depth=depth):
                reply, trace = self.read("芦苇工单 T-16", depth=depth)
                self.assertIn(label, trace)
                self.assertIn("共核对 3 次，排除 2 次", trace)
                self.assertIn("条件不符 1", trace)
                self.assertIn("引用受限 1", trace)
                self.assertEqual(len(reply["sources"]), 1)
                self.assertNotIn("lab@", str(reply))
                self.assertNotIn(reply["sources"][0]["id"], trace)
        self.assertEqual(self.store.state(self.actor)["calls"], [])

    def test_empty_unknown_and_ambiguous_still_explain_abstention(self):
        _, trace = self.read("金鲤演出")
        self.assertIn("当前范围没有候选", trace)
        for name in ("a", "b", "c"):
            self.note("金鲤演出", "安排在周五", record=dict(topic="剧院", branch=name))
        result, trace = self.read("金鲤演出")
        self.assertEqual(result["sources"], [])
        self.assertIn("提前停止", trace)
        self.assertIn("需先明确主题或分支", trace)
        self.assertIn("共核对 2 次", trace)
        result, trace = self.read("金鲤演出", topic="剧院", branch="c")
        self.assertEqual(result["sources"][0]["branch"], "c")
        self.assertIn("共核对 1 次", trace)
        with patch.object(self.store.encoder, "encode", side_effect=AssertionError("encoder used")):
            reply = ask.collect(self.store, self.actor, ask.Request(query="怎么"))
            self.assertIn("本次未检索", reply["steps"][0])

    def test_link_inspections_and_repeated_quotes_do_not_displace_distinct_evidence(self):
        tail = self.note("叶子", "北门开场")
        middle = self.note("索引", "参看附页", related=[tail["id"]])
        self.note("戏台搭建", "记录搭建流程", related=[middle["id"]])
        result, trace = self.read("戏台搭建", depth="explore")
        self.assertIn("关联 2 跳", trace)
        self.assertIn("待核对线索 2", trace)
        self.assertEqual(len(result["sources"]), 3)
        for _ in range(51):
            self.note("戏台搭建", "戏台搭建先确认楼层。")
        result, trace = self.read("戏台搭建", depth="fast", limit=2)
        self.assertEqual(len({s["excerpt"] for s in result["sources"]}), 2)
        self.assertIn("重复 50 条", trace)
