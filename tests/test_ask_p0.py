"""Synthetic regressions for local keyword requests, citation windows and visibility."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import tempfile

import agent_ask as ask
import ask_routes as routes
from memory import Store
from test_store import Stub


class LocalRetrieval(TestCase):
    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.actor = self.store.auth(self.store.issue("owner", "lab", "Fixture", "studio", True))

    def save(self, title, body, **extra):
        return self.store.save(self.actor, dict(title=title, body=body, **extra))

    def run_query(self, query, **options):
        return ask.collect(self.store, self.actor, ask.Request(query=query, **options))

    def test_keyword_lead_requires_multiple_terms_and_passage_support(self):
        query = "温室 灌溉 启动条件"
        title, body = "温室大棚", "自动灌溉需检查湿度。"
        real = self.save(title, body)
        unrelated = self.save(title, "屋顶安装通风扇。")
        hidden = self.save(title, body + "联系 person@example.invalid。")
        stale = self.save(title, body + "旧版。", status="archived")
        ids = [n["id"] for n in (hidden, unrelated, real, stale)]
        for support in (.32, .78):
            results = {uid: routes.Passage(support, .83, 0) for uid in ids}
            ranked = [(1., uid, support, True, 0) for uid in ids]
            with patch.object(routes, "semantic", return_value=results), \
                    patch.object(ask.ranking, "rank", return_value=ranked):
                data = self.run_query(query)
                self.assertTrue(data["needs_review"])
                self.assertNotIn("example.invalid", str(data))
                self.assertEqual([s["id"] for s in data["sources"]],
                                 [real["id"]] if support > .7 else [])
                if data["sources"]:
                    self.assertIn("待核对线索", data["answer"])
                self.assertFalse(self.run_query(query + " run-34")["sources"])
                self.assertFalse(self.run_query(query + " 费用")["sources"])

    def test_date_anchors_select_correct_window_in_long_documents(self):
        for separator in ("。", ""):
            with self.subTest(separator=separator):
                needle = "2026-10-31 蓝队抵达西门。"
                title = "巡演接驳" + ("乙" if separator else "甲")
                body = ("2026-10-30 巡演接驳，蓝队抵达东门" + separator
                        + ("安全培训" + separator) * 100 + needle)
                self.save(title, body)
                answer = self.run_query("2026-10-31 " + title, depth="fast")
                self.assertIn(needle, answer["sources"][0]["excerpt"])
                self.assertNotIn("东门", answer["answer"])
                self.assertFalse(self.run_query("2026-10-29 " + title)["sources"])

    def test_exact_identifier_cannot_be_borrowed_across_fields(self):
        self.save("滤镜校验", "核对编号 lens-98，蓝色滤镜正常。", record=dict(
            topic="镜头", branch="lab", stage="tested", evidence="滤镜校验回执 lens-99"))
        opt = dict(topic="镜头", branch="lab")
        answer = self.run_query("滤镜校验 lens-98", **opt)
        self.assertIn("原文「核对编号 lens-98", answer["answer"])
        self.assertNotIn("lens-99", answer["answer"])
        self.assertFalse(self.run_query("滤镜校验 lens-98 lens-99", **opt)["sources"])
        self.assertFalse(self.run_query("滤镜校验 lens-97", **opt)["sources"])

    def test_zero_weight_excluded_before_both_vector_scans(self):
        keep = self.save("温室材料", "使用中空板。")
        hide = self.save("温室材料", "已撤回。")
        extension = SimpleNamespace(hints=lambda *_: {hide["id"]: 0.})
        vector_keys = []
        batches = self.store.vectors.batches

        def inspect(*args):
            for spans, matrix in batches(*args):
                vector_keys.append([uid for uid, size in spans])
                yield spans, matrix

        with patch.object(routes, "evolution", extension), \
                patch.object(self.store.vectors, "batches", side_effect=inspect):
            result = self.run_query("温室材料")
            self.assertEqual([row["id"] for row in result["sources"]], [keep["id"]])
            self.assertEqual(vector_keys, [[keep["id"]], [keep["id"]]])
