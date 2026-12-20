"""Independent local checks of evidence selection across the four Ask modes."""

from datetime import datetime, timezone
import tempfile
from unittest import TestCase
from unittest.mock import patch

import agent_ask as ask
import agent_tools
import ask_routes as routes
import evolution
from memory import Store
from test_store import Stub


class Evidence(TestCase):
    modes = ("fast", "smart", "deep", "explore", "auto")

    def setUp(self):
        self.store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        self.actor = self.store.auth(self.store.issue("owner", "lab", "Fixture", "studio", True))

    def save(self, title, body, **extra):
        return self.store.save(self.actor, dict(title=title, body=body, **extra))

    def answers(self, query, **params):
        for mode in self.modes:
            yield ask.collect(self.store, self.actor, ask.Request(query=query, depth=mode, **params))

    def test_dates_match_across_calendar_formats_but_not_different_years(self):
        target = self.save("水彩补课", "2026-07-05 补课改到中午。")
        self.save("水彩补课", "2025/07/05 补课改到晚上。")
        for data in self.answers("2026年7月5日 水彩补课"):
            self.assertEqual([s["id"] for s in data["sources"]], [target["id"]])
            self.assertIn("2026-07-05", data["answer"])
        for data in self.answers("7月5日 水彩补课"):
            self.assertTrue(data["needs_review"])
            self.assertEqual(len(data["sources"]), 2)
        for data in self.answers("2027-07-05 水彩补课"):
            self.assertFalse(data["sources"])
        self.assertNotEqual(routes.dates("v2.10.0"), routes.dates("v2.1.0"))
        self.assertNotEqual(routes.dates("2026-02-30"), routes.dates("2026-03-02"))

    def test_short_identifier_and_named_product_are_required(self):
        alpha = self.save("卡片归档", "原编号 T-64 存在左侧。")
        self.save("卡片归档", "原编号 U-64 存在右侧。")
        self.save("卡片归档", "原编号 T-640 已修改。")
        self.save("卡片归档", "原编号 #64 欠复查。")
        self.save("Sova 日历", "日历同步默认间隔一周。")
        for query in ("T-64", "Ｔ－６４", "T-64 卡片归档"):
            for data in self.answers(query):
                self.assertEqual([s["id"] for s in data["sources"]], [alpha["id"]])
        for data in self.answers("＃６４"):
            self.assertEqual([s["excerpt"] for s in data["sources"]], ["原编号 #64 欠复查。"])
        for data in self.answers("Boro 日历同步默认间隔"):
            self.assertFalse(data["sources"])

    def test_constrained_sentence_in_long_body_beats_title_repetition(self):
        self.save("日间展览", "日间展览售票政策下次再议。" + "预先核对票根。" * 90 + "票价三十元。")
        for data in self.answers("日间展览多少钱？"):
            self.assertIn("票价三十元", data["sources"][0]["excerpt"])
            self.assertNotIn("下次再议", data["answer"])

    def test_wrong_attribute_and_unrelated_price_are_not_evidence(self):
        self.save("节日手册", "装订时留出干燥空间。其他展品另加二十元。")
        for query in ("节日手册多少钱？", "节日手册有多少厘米？",
                      "节日手册的负责人是谁？", "节日手册是否采用黑纸？", "节日手册什么时候交付？"):
            for data in self.answers(query):
                self.assertFalse(data["sources"])

    def test_different_receipt_cannot_upgrade_a_body_or_heading(self):
        self.save("工单 T-64", "T-64 正在打包。", record=dict(
            topic="灰度", stage="released", evidence="T-65 发布完成", certainty="confirmed"))
        for data in self.answers("T-64 发布了吗？", topic="灰度"):
            self.assertTrue(data["needs_review"])
            self.assertIn("未找到对应的发布记录", data["answer"])
            self.assertNotIn("本人确认", data["answer"])
            self.assertNotIn("T-65", data["answer"])
            self.assertEqual(data["sources"][0]["stage"], "unknown")
        self.save("2026-08-31 更新", "增加一个入口", record=dict(
            topic="入口", stage="released", evidence="2026-09-01 发布回执", certainty="confirmed"))
        for data in self.answers("2026-08-31 发布了吗？", topic="入口"):
            self.assertTrue(data["needs_review"])
            self.assertNotIn("2026-09-01", data["answer"])
            self.assertEqual(data["sources"][0]["stage"], "unknown")

    def test_stage_outside_requested_limit_is_not_presented_as_quoted(self):
        for stage, text in (("tested", "测试通过"), ("released", "发布完成")):
            self.save(text, text, record=dict(topic="灰度", stage=stage, evidence=text, certainty="confirmed"))
        for data in self.answers("测试和发布", topic="灰度", limit=1):
            self.assertEqual(len(data["sources"]), 1)
            self.assertIn("未覆盖测试记录", data["answer"])
            self.assertTrue(data["needs_review"])

    def test_active_window_is_checked_again_between_scans(self):
        clock = self.enterContext(patch("evolution._now"))
        clock.return_value = datetime(2026, 8, 14, 12, tzinfo=timezone.utc)
        with patch("memory.stamp", return_value=clock.return_value.isoformat()):
            self.save("蓝湾接驳", "生效日期：2026-08-15。有效至 2026-08-16")
        with self.store.db(True) as db:
            evolution.handle(db, self.actor, dict(op="evolution.scan"))
        for day, visible in ((14, False), (15, True), (17, False)):
            clock.return_value = clock.return_value.replace(day=day)
            for data in self.answers("蓝湾接驳"):
                self.assertEqual(bool(data["sources"]), visible)

    def test_ordinary_web_slug_is_omitted_without_releasing_other_locations(self):
        sentence = "茶具校对按清单逐项点数。"
        slug = "how-to-manage-a-list-of-components-across-several-independent-teams"
        doc = self.save("茶具", sentence + "参考链接：https://lab.example.invalid/" + slug)
        for data in self.answers("茶具校对"):
            self.assertEqual([s["excerpt"] for s in data["sources"]], [sentence])
            self.assertTrue(data["needs_review"])
            self.assertNotIn("example.invalid", str(data))
        self.assertTrue(agent_tools.local_only(doc["body"]))
        prefix = "茶具盒校对按清单点数。参考链接：https://lab.example.invalid/"
        for path in ("Z9a7" * 9, slug + "?page=2"):
            self.save("茶具盒", prefix + path)
        for path in ("access/" + "x" * 50, "token/" + slug):
            with self.assertRaises(ValueError):
                self.save("茶具盒", prefix + path)
        for data in self.answers("茶具盒校对"):
            self.assertFalse(data["sources"])
