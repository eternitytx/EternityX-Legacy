"""Synthetic cross-batch evidence with an isolated term extractor."""
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import curator_store
from horizon_taxonomy import apply
from test_curator_discovery_v25 import row


class Taxonomy(TestCase):
    def test_cross_batch_and_local_hierarchy(self):
        rows = [
            row("a", "光谱观测", "棱镜校准采用双线标准。", 1),
            row("b", "光谱观测", "棱镜校准后比对误差。", 2),
            row("c", "岩层取样 扫描成像", "隐藏内容", 3, metadata=True),
            row("d", "岩层取样", "扫描成像使用分层切片。", 4),
            row("e", "岩层取样", "记录深度差异。", 5),
            row("f", "光谱观测", "棱镜校准后比对误差。", 6),
        ]
        cards = {c["id"]: c for c in rows}
        plans = {k: dict(paths=[["项目", "青枫"]]) for k in cards}
        def shared(group, **kwargs):
            self.assertFalse(any(c["metadata"] and c["body"] for c in group))
            return ["岩层取样", "扫描成像", "更新", "隐藏内容"]

        self.enterContext(patch.dict(sys.modules, horizon_terms=SimpleNamespace(shared=shared)))
        decision = dict(ids=["a", "b"], path=["光谱观测", "棱镜校准"])
        batch = [decision, dict(decision, ids=["b", "a"]), dict(decision, path=["模型臆测"])]
        result = apply(cards, plans, batch)
        self.assertEqual(apply(cards, plans, batch), result)
        self.assertEqual([r for r in result if r["origin"] == "astra"], [
            dict(path=["知识分类", "光谱观测", "棱镜校准"], origin="astra",
                 refs=[dict(id="a", revision=1), dict(id="b", revision=1)])])
        self.assertIn(dict(path=["知识分类", "岩层取样", "扫描成像"], count=2),
                      curator_store.directories(plans))
        self.assertEqual(plans["a"]["paths"][0], ["项目", "青枫"])
        self.assertNotIn("隐藏内容", str(result))
        self.assertEqual(len(plans["a"]["paths"]), 2)
        for other in (dict(rows[-1], body=rows[0]["body"]), dict(rows[1], locked=True), dict(rows[1], branch="dev"),
                      dict(rows[1], revision=2), dict(rows[1], conflict=True),
                      dict(rows[1], event=dict(rows[1]["event"], owner="elsewhere"))):
            trial = dict(a=rows[0], b=dict(other, id="b", event=dict(other["event"], note="b")))
            self.assertFalse(apply(trial, dict(a={}, b={}), batch))

    def test_sibling_compounds_make_a_parent_until_support_is_lost(self):
        facts = ["东区为三毫秒。", "西区为五毫秒。", "节点按星形连接。", "边缘接入双链路。"]
        rows = [row(str(i), topic, facts[i-1], i, metadata=False)
                for i, topic in enumerate(["网络延迟", "网络延迟", "网络拓扑", "网络拓扑"], 1)]
        cards = {c["id"]: c for c in rows}
        plans = {k: dict(paths=[]) for k in cards}
        result = apply(cards, plans, [])
        self.assertEqual({tuple(c["path"]) for c in result},
            {("知识分类","网络","网络延迟"), ("知识分类","网络","网络拓扑")})
        self.assertIn(dict(path=["知识分类","网络"], count=4), curator_store.directories(plans))
        plans = {k: dict(paths=[]) for k in cards}
        cards["3"]["locked"] = True
        self.assertEqual([c["path"] for c in apply(cards, plans, [])], [["知识分类","网络延迟"]])
