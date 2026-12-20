"""Synthetic, permission-bound route tests, independent of any assessment corpus."""

from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
from pydantic import ValidationError

import agent_ask as ask
import ask_routes as routes
from memory import Store
from test_store import Stub


class RouteTests(unittest.TestCase):
    def test_content_bound_term_intersections_and_eviction(self):
        cache = routes.LocalTerms()
        cache.room = 96
        text = "上一个版本的交付记录 / Alpha-42"
        for tokenize in (ask.tools._signals, ask.ranking.terms):
            words = tokenize("交付记录 Alpha-42")
            overlap = cache.intersection(words, tokenize)
            for body in (text, text, "下一版 Beta-23", "无关的内容", text, ""):
                self.assertEqual(overlap(body), words & tokenize(body))
            self.assertLessEqual(len(cache.entries), 2)
            self.assertNotIn("Alpha", repr(cache.entries))
            self.assertNotIn("交付", repr(cache.entries))

    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.owner = self.actor("alice")
        self.other = self.actor("bob")

    def actor(self, user, private=True, project="demo"):
        return self.store.auth(self.store.issue(user, project, "Lab", "studio", private))

    def save(self, title, body, *, actor=None, branch=None, **kw):
        if branch is not None:
            kw["record"] = dict(topic="剧院", branch=branch, stage="tested", evidence="调试回执")
        return self.store.save(actor or self.owner, dict(title=title, body=body, **kw))

    def ask(self, query, depth="auto", *, actor=None, **kw):
        result = ask.collect(self.store, actor or self.owner, ask.Request(query=query, depth=depth, **kw))
        self.assertLessEqual(len(result["steps"]), 3)
        self.assertLessEqual(len(result["sources"]), kw.get("limit", 6))
        return result

    def test_depth_validation_and_vector_budget(self):
        self.save("海报", "海报装裱用木框")
        self.assertEqual(ask.Request(query="海报").depth, "auto")
        self.assertEqual(ask.Request(query="海报", depth="deep").model_dump()["depth"], "deep")
        for bad in ("cloud", "FAST", 1, None, True):
            with self.assertRaises(ValidationError):
                ask.Request(query="海报", depth=bad)
        for mode, expected in [("fast", 0), ("smart", 1), ("deep", 2), ("explore", 2)]:
            with patch.object(self.store.encoder, "encode", wraps=self.store.encoder.encode) as enc:
                data = self.ask("请问海报装裱怎么做？", mode)
                self.assertEqual(enc.call_count, expected)
                self.assertEqual(data["sources"][0]["title"], "海报")

    def test_semantic_only_and_long_passage(self):
        # A synthetic two-dimensional encoder fixes the relevant passage,
        # including a query without even one shared Chinese bigram.
        class Tiny:
            key = "synthetic-passages"
            dims = 2

            def encode(self, text):
                related = "熄灯" in text or "几点关掉" in text
                return np.array([1., 0.] if related else [0., 1.], dtype="<f4")

        self.store.encoder = Tiny()
        tail = "阅览室熄灯时间为九点。"
        note = self.save("场馆规则", "背景。" * 420 + tail)
        query = "大家几点关掉照明？"
        self.assertFalse(self.ask(query, "fast")["sources"])
        result = self.ask(query, "smart")
        self.assertTrue(result["needs_review"])
        self.assertIn("待核对", result["answer"])
        self.assertIn(tail, result["sources"][0]["excerpt"])
        self.assertEqual(result["sources"][0]["id"], note["id"])
        with patch.object(routes, "adaptation", SimpleNamespace(tune=lambda *_: {"semantic_weight": 0})):
            self.assertFalse(self.ask(query, "smart")["sources"])
        self.save("修订", "现已变更", id=note["id"], revision=1)
        self.assertFalse(self.ask(query, "smart")["sources"])

    def test_two_hops_only_in_explore_and_not_through_filtered_records(self):
        boundary = self.save("三跳之外", "不应抵达")
        leaf = self.save("座位图", "从北门上楼", related=[boundary["id"]])
        middle = self.save("楼层索引", "二楼有座位图", related=[leaf["id"]])
        head = self.save("演出入场", "请参阅楼层索引", related=[middle["id"]])
        for mode in ("fast", "auto", "smart", "deep"):
            result = self.ask("演出入场", mode)
            self.assertEqual([s["id"] for s in result["sources"]], [head["id"]])
        result = self.ask("演出入场", "explore")
        self.assertEqual([s["id"] for s in result["sources"]], [n["id"] for n in (head, middle, leaf)])
        self.assertTrue(result["needs_review"])
        self.assertEqual(result["answer"].count("待核对线索"), 2)
        self.assertEqual(len(self.ask("演出入场", "explore", limit=2)["sources"]), 2)
        self.save("楼层索引", "内容撤回", id=middle["id"], revision=1, status="archived")
        self.assertEqual(len(self.ask("演出入场", "explore")["sources"]), 1)

    def test_optional_extensions_cannot_expand_visibility_or_restore_hidden_rows(self):
        secret = self.save("不可见", "联系 alice@example.invalid", branch="x")
        hidden = self.save("开场说明", "已失效", branch="x")
        foreign = self.save("隔离项", "外部资料", actor=self.other, branch="x")
        outside = self.save("别的空间", "外部资料", actor=self.actor("alice", project="elsewhere"), branch="x")
        inactive = self.save("旧稿", "草稿", branch="x", status="draft")
        branch = self.save("异分支", "不应出现", branch="X")
        permitted = self.save("灯光控制", "蓝光", branch="x")
        ordinary = self.save("未分类", "普通条目")
        seed = self.save("开场说明", "见灯光控制", branch="x")
        ids = [n["id"] for n in (secret, hidden, foreign, outside, inactive, branch, permitted, ordinary, seed)]
        extension = SimpleNamespace(hints=lambda *_: {hidden["id"]: 0.}, neighbors=lambda *_: ids)
        with patch.object(routes, "evolution", extension):
            result = self.ask("开场说明", "explore", topic="剧院", branch="x")
            self.assertEqual([s["id"] for s in result["sources"]], [seed["id"], permitted["id"]])
            self.assertNotIn("example.invalid", str(result))
            with self.assertRaises(PermissionError):
                self.ask("开场说明", "explore", actor=self.actor("alice", False), topic="剧院")

    def test_shared_only_never_traverses_private_edges(self):
        note = self.save("私人详情", "内部数据")
        public = self.save("共享指南", "公开事项", scope="shared", related=[note["id"]])
        extension = SimpleNamespace(hints=lambda *_: {}, neighbors=Mock(return_value=[note["id"]]))
        with patch.object(routes, "evolution", extension):
            result = self.ask("共享指南", "explore", actor=self.actor("bob", False))
            self.assertEqual([s["id"] for s in result["sources"]], [public["id"]])
            extension.neighbors.assert_not_called()

    def test_both_search_and_expansion_respect_constraints(self):
        one = self.save("复测报告", "2026-07-09 run-888")
        self.save("返修登记", "2026-07-08 run-887", related=[one["id"]])
        for mode in ("fast", "auto", "deep", "explore"):
            self.assertFalse(self.ask("2026-07-07 的返修登记呢？", mode)["sources"])
            self.assertFalse(self.ask("返修登记 run-886 怎么样了？", mode)["sources"])
            self.assertEqual(len(self.ask("run-887", mode)["sources"]), 1)

    def test_ambiguous_branches_still_abstain(self):
        for name in ("main", "next"):
            self.save("音乐节门票", "提前领票", branch=name)
        for mode in ("fast", "smart", "deep", "explore"):
            answer = self.ask("音乐节门票", mode, limit=1)
            self.assertFalse(answer["sources"])
            self.assertTrue(answer["needs_review"])

    def test_equidistant_semantic_only_and_unsupported_attributes_abstain(self):
        first = self.save("场馆音响", "混音台的电源刚换过")
        second = self.save("乐队排练", "下周到大剧院合练")
        scores = {row["id"]: routes.Passage(.8, .55, 0) for row in (first, second)}
        with patch.object(routes, "semantic", return_value=scores):
            result = self.ask("客房里有没有备用的拖鞋？", "deep")
            self.assertFalse(result["sources"])
            self.assertTrue(result["needs_review"])
            self.assertFalse(self.ask("场馆音响的价格是多少？")["sources"])
            self.assertFalse(self.ask("场馆音响用的是哪种无线协议？")["sources"])

    def test_extension_failure_does_not_bypass_filters(self):
        self.save("会场编号", "甲厅")
        extension = SimpleNamespace(hints=Mock(side_effect=PermissionError))
        with patch.object(routes, "evolution", extension), self.assertRaises(PermissionError):
            self.ask("会场编号", "fast")

    def test_no_encoder_keeps_lexical_and_evidence_routes(self):
        self.save("乐谱校对", "第三小节", branch="dev")
        self.store.encoder = None
        for depth in ("fast", "smart", "deep", "explore", "auto"):
            with self.subTest(depth=depth):
                data = self.ask("调试回执", depth, topic="剧院", branch="dev")
                self.assertEqual(data["sources"][0]["excerpt"], "调试回执")
                self.assertEqual(data["sources"][0]["stage"], "tested")
                self.assertNotIn("向量", "".join(data["steps"]))

    def test_native_route_runs_before_shortlist_and_promotes_distinct_sources(self):
        query = "剧院后台的演员在演出前应该到哪里领取自己的化妆用品？"
        for i in range(60):
            self.save("后台领取用品", f"演员登记表{i}")
        primary = self.save("剧院后台", "化妆用品在侧门领取")
        with self.assertRaises(PermissionError):
            self.save("演出前", "后台领取在二楼", actor=dict(self.owner, client="Calendar"))
        calendar = self.store.auth(self.store.issue("alice", "demo", "Calendar", "studio", True))
        other = self.save("演出前", "后台领取在二楼", actor=calendar)
        sensitive = self.save("剧院后台", "演员联系 lab@example.invalid")
        private = self.save("剧院后台", "内部安排", actor=self.other)
        routed = [sensitive, private, primary, other]
        ranking = [(1., n["id"], .71, True, 0) for n in routed]
        with patch.object(ask.ranking, "rank", return_value=ranking) as native, \
             patch.object(routes, "semantic", return_value={}):
            result = self.ask(query, limit=8)
        self.assertEqual(native.call_count, 1)
        where, args = native.call_args.args[1]
        self.assertNotIn(primary["id"], args)
        self.assertIn("n.owner", where)
        self.assertTrue(result["needs_review"])
        self.assertEqual(len(result["sources"]), 4)
        self.assertEqual([s["id"] for s in result["sources"][:2]], [primary["id"], other["id"]])
        self.assertNotIn("example.invalid", str(result))
        self.assertNotIn(private["id"], str(result))
        self.assertEqual(result["answer"].count("待核对线索"), 4)

    def test_weak_excerpts_follow_direct_quotes_and_do_not_repeat(self):
        query = "剧院后台的演员在演出前应该到哪里领取自己的化妆用品？"
        direct = self.save("剧院后台的演员在演出前领取自己的化妆用品", "登记后去侧门")
        extra = self.save("演员手册", "剧院后台还有备用柜")
        copy = self.save("后台说明", "剧院后台还有备用柜")
        passages = {row["id"]: routes.Passage(.72, .68, 0) for row in (extra, copy)}
        with patch.object(routes, "semantic", return_value=passages):
            result = self.ask(query)
            self.assertEqual(result["sources"][0]["id"], direct["id"])
            self.assertEqual(len(result["sources"]), 2)
            self.assertEqual(result["answer"].count("待核对线索"), 1)
            self.assertIn("[2] 待核对线索", result["answer"])
            self.assertEqual(len(self.ask(query, limit=1)["sources"]), 1)

    def test_negative_request_keeps_the_negative_clause_and_exact_reference(self):
        padding = "仓库盘点结束后关灯。" * 75
        self.save("归档资料", "可以公开归档资料，核对单 file-77")
        self.save("归档资料", "禁止公开归档资料，核对单 file-770")
        self.save("归档资料", "禁止公开归档资料，核对单 file-77", branch="other")
        self.save("归档资料", padding + "禁止公开归档资料，核对单 file-77。" + padding, branch="work")
        for depth in ("fast", "smart", "deep", "explore"):
            with self.subTest(depth=depth):
                answer = self.ask("哪些归档资料禁止公开 file-77？", depth)
                # Ambiguity across scopes must not be resolved by vector scores.
                self.assertFalse(answer["sources"])
                scoped = self.ask("哪些归档资料禁止公开 file-77？", depth, topic="剧院", branch="other")
                self.assertEqual(len(scoped["sources"]), 1)
                self.assertIn("禁止公开", scoped["answer"])
        isolated = self.save("隔离材料", padding + "禁止公开隔离材料，核对单 file-88。" + padding)
        self.save("隔离材料", "核对单 file-88，允许公开隔离材料。")
        self.save("隔离材料", "禁止带走原件。核对单 file-88，允许公开隔离材料。")
        result = self.ask("哪些隔离材料禁止公开 file-88？")
        self.assertEqual([s["id"] for s in result["sources"]], [isolated["id"]])
        self.assertIn("禁止公开隔离材料，核对单 file-88", result["answer"])
