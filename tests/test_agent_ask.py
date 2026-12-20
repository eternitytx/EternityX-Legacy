"""No external model, network, user data or running service required."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pydantic import ValidationError

import agent_ask as ask
from memory import Store
from test_store import Stub


class AskTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(self.root, Stub())
        self.studio = self.actor("a", access="studio")
        self.reader = self.actor("a")
        self.bob = self.actor("b", access="studio")

    def actor(self, owner, project="space", access="read", private=True):
        return self.store.auth(self.store.issue(owner, project, "Fixture", access, private))

    def save(self, title, body, actor=None, **kw):
        return self.store.save(actor or self.studio, dict(title=title, body=body, **kw))

    def project(self, title, body, stage="tested", evidence="隔离检查通过",
                topic="青枫", branch="", certainty="reported", **kw):
        return self.save(title, body, record=dict(topic=topic, branch=branch, stage=stage,
                         evidence=evidence, certainty=certainty), **kw)

    def ask(self, query, actor=None, **kw):
        result = ask.collect(self.store, actor or self.reader, ask.Request(query=query, **kw))
        self.assertEqual(set(result), {"answer", "sources", "steps", "needs_review"})
        self.assertLessEqual(len(result["steps"]), 3)
        self.assertLessEqual(len(result["sources"]), kw.get("limit", 6))
        for i, source in enumerate(result["sources"], 1):
            self.assertEqual(set(source), {"id", "revision", "title", "excerpt", "client",
                                          "scope", "kind", "topic", "branch", "stage"})
            self.assertIn(f"[{i}]", result["answer"])
            self.assertIn(source["excerpt"], result["answer"])
        return result

    def test_request_strict(self):
        self.assertEqual(ask.Request(query="短问").model_dump(),
                         dict(query="短问", topic="", branch="", limit=6))
        for invalid in (dict(query="  短 "), dict(query=" "), dict(query="字" * 401),
                        dict(query=False), dict(limit=True), dict(limit="2"), dict(limit=9),
                        dict(limit=0), dict(owner="b"), dict(model="cloud"),
                        dict(branch="work"), dict(topic=" ", branch="work"),
                        dict(topic="青枫\n"), dict(branch=None)):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                ask.Request(**dict(dict(query="问题"), **invalid))

    def test_acl_and_visibility(self):
        private = self.save("复盘样本", "复盘样本仅本人")
        shared = self.save("复盘样本二", "复盘样本公开", self.bob, scope="shared")
        self.save("复盘样本三", "其他人私有", self.bob)
        self.save("复盘样本四", "跨空间共享", self.actor("a", "other", "studio"), scope="shared")
        self.save("复盘样本五", "草稿", status="draft")
        self.save("复盘样本六", "归档", status="archived")
        for access in ("read", "write", "studio"):
            data = self.ask("复盘样本", self.actor("a", access=access))
            self.assertEqual({s["id"] for s in data["sources"]}, {private["id"], shared["id"]})
        for access in ("read", "studio"):
            restricted = self.actor("a", access=access, private=False)
            self.assertEqual([s["id"] for s in self.ask("复盘样本", restricted)["sources"]], [shared["id"]])
            with self.assertRaises(PermissionError):
                self.ask("复盘样本", restricted, topic="青枫")
        with self.assertRaises(PermissionError):
            self.ask("复盘样本", dict(self.reader, access="ticket"))

    def test_no_write_no_raw_query_and_no_network(self):
        self.save("排班冲突", "先核对组别。")
        self.save("排班冲突处理", "复核日期。")
        query = "请问排班冲突怎么处理？"
        before = {p.name: p.read_bytes() for p in self.root.glob("*.sqlite")}
        with patch("socket.socket", side_effect=AssertionError), \
             patch.object(self.store, "search", side_effect=AssertionError), \
             patch.object(self.store.encoder, "encode", wraps=self.store.encoder.encode) as encode, \
             patch.object(ask.ranking, "rank", wraps=ask.ranking.rank) as rank:
            result = self.ask(query)
        self.assertEqual(len(result["sources"]), 2)
        self.assertEqual(encode.call_count, 1)
        self.assertEqual(rank.call_count, 1)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.glob("*.sqlite")})
        self.assertNotIn(query, str(result))

    def test_strict_branch_and_evidence(self):
        good = self.project("隔离测试", "验证完成", evidence="来自 run-42 的测试")
        self.project("别处", "测试", evidence="run-42", branch="work")
        self.project("相似编号", "测试", evidence="run-420")
        self.project("其他人", "测试", evidence="run-42", actor=self.bob)
        self.project("其他主题", "测试", evidence="run-42", topic="青枫二")
        self.save("普通", "run-42")
        self.assertFalse(self.ask("run-42", limit=1)["sources"])
        self.assertFalse(self.ask("run-42", topic="青枫", branch="Work")["sources"])
        data = self.ask("ＲＵＮ-42", topic="青枫")
        self.assertEqual([s["id"] for s in data["sources"]], [good["id"]])
        self.assertEqual(data["sources"][0]["excerpt"], "来自 run-42 的测试")
        self.assertEqual(data["sources"][0]["stage"], "tested")

    def test_status_never_infers_release(self):
        self.project("部署计划", "计划下周部署", "proposed", "")
        self.project("接口验证", "测试通过", certainty="confirmed")
        self.project("另一个分支", "凌晨发布", "released", branch="work")
        data = self.ask("青枫上线了吗？", topic="青枫")
        self.assertTrue(data["needs_review"])
        self.assertIn("未找到", data["answer"])
        self.assertIn("计划下周部署", data["answer"])
        self.assertIn("未找到对应的发布记录", data["answer"])
        self.assertEqual({s["stage"] for s in data["sources"]}, {"proposed", "tested"})
        release = self.project("发布", "部署完成", "released", "发布回执 run-59", certainty="confirmed")
        data = self.ask("现在是否已经上线？", topic="青枫", limit=1)
        self.assertEqual(data["sources"][0]["id"], release["id"])
        self.assertIn("发布回执 run-59", data["answer"])
        self.assertFalse(data["needs_review"])
        self.assertTrue(self.ask("项目进度如何", topic="青枫")["sources"])

    def test_no_model_long_tail_and_stale_revisions(self):
        body = "背景。" * 450 + "旧版导出工具在右侧菜单。"
        note = self.save("使用说明", body)
        reader = Store(self.root, None)
        with patch.object(self, "store", reader):
            src = self.ask("导出工具在哪里？")["sources"][0]
            self.assertIn(src["excerpt"], body)
            self.assertIn("旧版导出工具", src["excerpt"])
            self.assertLessEqual(len(src["excerpt"]), 220)
        self.save("使用说明", "新版在工具栏", id=note["id"], revision=1)
        self.assertFalse(self.ask("导出工具")["sources"])
        self.assertEqual(self.ask("新版在工具栏")["sources"][0]["revision"], 2)
        self.save("使用说明", "新版在工具栏", id=note["id"], revision=2, status="archived")
        self.assertFalse(self.ask("新版在工具栏")["sources"])

    def test_reject_sensitive_before_encoding_and_screen_sources(self):
        with patch.object(self.store.encoder, "encode", side_effect=AssertionError):
            for query in ("口令是 fixture", "token=fixture", "a@example.invalid", "/Users/fixture/key"):
                with self.assertRaises(ValueError) as error:
                    self.ask(query)
                self.assertNotIn("fixture", str(error.exception))
            with self.assertRaises(ValueError):
                self.ask("任务报告", topic="a@example.invalid")
        self.save("故障修复", "发送至 a@example.invalid")
        self.project("故障修复", "修复完成", evidence="联系 a@example.invalid")
        self.save("https://example.invalid", "故障修复")
        self.assertFalse(self.ask("故障修复")["sources"])

    def test_low_relevance_and_bound(self):
        self.save("设备记录", "2026-12-16 排班更新")
        for query in ("2026-12-16", "排班冲突", "今天完成什么测试", "不存在的库存明细"):
            data = self.ask(query)
            self.assertTrue(data["needs_review"])
            self.assertEqual(data["sources"], [])
        for i in range(55):
            self.save(f"排班冲突{i}", f"核对记录{i}")
        with patch.object(ask.ranking, "rank", wraps=ask.ranking.rank) as rank:
            data = self.ask("排班冲突", limit=8)
            self.assertEqual(len(data["sources"]), 8)
            self.assertLessEqual(len(rank.call_args.args[1][1]), 48)

    def test_status_date_and_latest_release_evidence(self):
        with patch("memory.stamp", side_effect=["2026-01-01", "2026-01-02"]):
            old = self.project("试运行", "旧版", "released", "2026-01-01 一期回执", certainty="confirmed")
            newest = self.project("正式版", "新版", "released", "2026-01-02 二期回执")
        current = self.ask("上线了吗", topic="青枫", limit=1)
        self.assertEqual(current["sources"][0]["id"], newest["id"])
        self.assertTrue(current["needs_review"])
        past = self.ask("2026-01-01 上线了吗", topic="青枫")
        self.assertEqual([s["id"] for s in past["sources"]], [old["id"]])
        self.assertFalse(self.ask("2026-01-03 上线了吗", topic="青枫")["sources"])

    def test_conflicting_originals_are_not_resolved_by_limit(self):
        self.save("导出设置", "导出格式为表格")
        self.save("导出设置", "导出格式为纯文本")
        result = self.ask("导出设置是什么", limit=1)
        self.assertTrue(result["needs_review"])
        self.assertIn("差异", result["answer"])
        self.assertEqual(len(result["sources"]), 1)

    def test_browser_questions_retrieve_active_originals_with_and_without_vectors(self):
        from agent_browser import populate

        owner = self.store.auth(populate(self.store, "a", "dark"))
        self.save("备份报错", "只在这一次备份时断电。", owner)
        self.save("发布回执", "旧版本已经上线。", owner)
        for encoder in (self.store.encoder, None):
            with self.subTest(vector=bool(encoder)), patch.object(self.store, "encoder", encoder):
                habit = self.ask("我的备份习惯是怎样的？", owner)
                self.assertEqual([s["title"] for s in habit["sources"]], ["每周备份"])
                self.assertIn("周五备份工作资料，并在空目录验证恢复。", habit["answer"])
                plan = self.ask("最近一次上线计划是什么？", owner)
                self.assertEqual([s["title"] for s in plan["sources"]], ["上线计划"])
                self.assertIn("周五完成第一轮测试后再安排发布。", plan["answer"])
                self.assertNotIn("下周一", plan["answer"])
                self.assertEqual(plan["sources"][0]["stage"], "unknown")
                self.assertNotIn("发布记录", plan["answer"])
                self.assertTrue(plan["needs_review"])
                export = self.ask("导出功能已经上线了吗？有验收记录吗？", owner)
                self.assertEqual([s["title"] for s in export["sources"]], ["导出功能核验"])
                self.assertIn("没有发布证据", export["answer"])
                self.assertIn("未找到对应的发布记录、验收记录", export["answer"])
                self.assertTrue(export["needs_review"])
                for question in ("我的阅读习惯是怎样的？", "最近一次库存盘点上线计划是什么？",
                                 "2026-01-05 的上线计划是什么？"):
                    self.assertFalse(self.ask(question, owner)["sources"])

    def test_plan_is_scoped_before_latest_selection(self):
        with patch("memory.stamp", side_effect=["2026-01-01", "2026-01-02", "2026-01-03"]):
            self.project("上线计划", "旧安排", "proposed", "")
            recent = self.project("发布安排", "待评估", "proposed", "")
            self.project("上线计划", "其他分支", "proposed", "", branch="dev")
        query = "最近一次上线计划是什么？"
        self.assertFalse(self.ask(query)["sources"])
        self.assertEqual([s["id"] for s in self.ask(query, topic="青枫")["sources"]], [recent["id"]])
        self.assertFalse(self.ask(query, topic="青枫", branch="Dev")["sources"])
        self.assertFalse(self.ask(query, topic="青枫二")["sources"])
