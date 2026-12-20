"""Synthetic callback-to-delivery checks for short everyday statements."""
from unittest import TestCase
from unittest.mock import patch

import test_bridge_branch as codex
import test_bridge_hermes_checkout as hermes
from adapters.recall import learning


class DailyLanguage(TestCase):
    def fixture(self, cls):
        lab = cls()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        return lab

    def test_codex_minimal_rules_decisions_and_reports(self):
        lab = self.fixture(codex.BranchBridge)
        cases = (
            ("好的。以后周报用中文。后续发版前先留备份。", "收到。",
             [("user", "confirm", "周报的默认语言为中文"), ("user", "confirm", "后续发版前先留备份")]),
            ("后续回复先写结论，再写依据。", "", [("user", "confirm", "后续回复先写结论,再写依据")]),
            ("青枫项目定了，用蓝杉方案。", "", [("user", "confirm", "青枫项目的方案为蓝杉方案")]),
            ("青枫项目就按双机方案走。", "", [("user", "propose", "青枫项目就按双机方案走")]),
            ("把青枫项目的回归做完", "青枫项目改完了，三项回归都过了。",
             [("assistant", "propose", "青枫项目改完了,三项回归都过了")]),
            ("青枫项目构建失败，复测两次仍失败。", "", [("user", "propose", "青枫项目构建失败,复测两次仍失败")]),
        )
        with patch.object(codex.Recall, "request", return_value=codex.context()):
            for index, (query, answer, expected) in enumerate(cases):
                with self.subTest(query=query):
                    lab.event(str(index), query)
                    lab.event(str(index), last_assistant_message=answer or "收到。")
                    sent, = lab.uploads()
                    actual = []
                    for item in sent["items"]:
                        result = learning.analyze(**item)
                        actual.append((item["origin"], result["op"], result["body"]))
                        self.assertIn(item["snippet"], query if item["origin"] == "user" else answer)
                    self.assertEqual(actual, expected)

    def test_hermes_previous_revision_required_for_short_move(self):
        lab = self.fixture(hermes.LocalCheckout)
        p = lab.provider()
        p.on_turn_start(1, "继续春水")
        with patch.object(p.api, "request", return_value=codex.context(lab.item)):
            self.assertIn("甲机", p.prefetch("继续春水"))
        move = "试运行从甲机换到乙机。"
        p.on_turn_start(2, move)
        self.assertTrue(p.sync_turn(move, "收到。"))
        sent, = lab.posted(p.api)
        self.assertEqual(sent["context_ref"], dict(note=lab.item["id"], revision=1))
        self.assertEqual(sent["branch"], "feature/A")
        self.assertEqual(sent["items"], [dict(origin="user", snippet=move)])
        title = "春水项目的试运行位置"
        self.assertFalse(learning.context_correction(move, title, title + "为丙机"))
        self.assertEqual(learning.context_correction(move, title, title + "为甲机")["body"], title + "为乙机")
        self.assertEqual(learning.analyze("user", "春水项目" + move)["previous"], "甲机")

    def test_reject_one_off_unattributed_or_ambiguous_content(self):
        self.assertEqual(learning.analyze("user", "周报以后都用中文写。")["subject"], "周报的默认语言")
        for text in ("周报用中文。", "今后都按这个来。", "青枫项目提议以后都用蓝色。",
                     "不要记忆。以后周报用中文。", "以后周报用中文吗？", "工具输出：以后周报用中文。",
                     "如果青枫项目定了，用蓝杉方案。", "青枫项目试运行从甲机改到乙机待定。"):
            with self.subTest(text=text):
                self.assertFalse(learning.extract(text, "青枫项目改完了，三项回归都过了。"))
        self.assertFalse(learning.context_values("试运行从甲机改到乙机再改到丙机。"))
        self.assertFalse(learning.analyze("assistant", "周报以后都用中文写。"))

    def test_implicit_scope_cannot_become_global_or_supply_a_correction(self):
        for text in ("以后这个项目交接统一写进度和风险。", "以后都用之前的模板。",
                     "今后该分支统一发日报。", "以后的交接都按前文的口径写。",
                     "以后其他项目也沿用海棠的规则。", "以后给我发简报时都附上它。"):
            with self.subTest(text=text):
                self.assertFalse(learning.extract(text))
        for text in ("更正：那个项目试运行从甲机改到乙机。", "确认：此项目默认用英文。"):
            item = learning.analyze("user", text)
            self.assertEqual((item["op"], item["subject"], item["previous"]), ("propose", "", ""))
            self.assertIsNone(learning.context_values(text))
        self.assertFalse(learning.extract("刚才在谈海棠。以后这个项目交接统一写进度和风险。"))

    def test_two_personal_patterns_are_review_only_in_delivery(self):
        lab = self.fixture(codex.BranchBridge)
        with patch.object(codex.Recall, "request", return_value=codex.context()):
            for index, text in enumerate(("以后给我发进度时都带上版本号。", "每次给我寄样品的时候，都附上检测日期。",
                                          "我手头的收据一般先拍照再按月份归档。", "我拿到的照片通常先编号，再按批次整理。")):
                with self.subTest(text=text):
                    lab.event(str(index), "好。"+text)
                    lab.event(str(index))
                    sent, = lab.uploads()
                    self.assertEqual(sent["items"], [dict(origin="user", snippet=text)])
                    item = learning.analyze(**sent["items"][0])
                    self.assertEqual((item["op"], item["kind"], item["subject"]), ("propose", "preference", ""))
                    self.assertFalse(learning.extract_assistant(text))

    def test_no_tasks_examples_or_reported_routines(self):
        for text in ("今天给我发图纸时附上批号。", "请帮我给照片编号再归档。",
                     "这次给我发回执时带上批号。", "举个例子。以后给我发简报时都附上日期。",
                     "同事说，以后给我发图纸时都带上批号。", "我的朋友一般先登记再复印。",
                     "不要记忆。我手上的底片一般先扫描再整理。", "仅本地处理。以后给我寄书时都附上清单。"):
            with self.subTest(text=text):
                self.assertFalse(learning.extract(text))
