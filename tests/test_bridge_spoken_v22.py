"""Synthetic, single-clause checks of the shared Codex/Hermes learning path."""
from unittest import TestCase

from adapters.recall.learning import analyze, eligible_turn, extract


class SpokenLearning(TestCase):
    def test_minimal_personal_evidence_for_review(self):
        for text, kind in (
            ("以后交接班次记得写明未结事项。", "preference"),
            ("我平常喝淡茶。", "preference"),
            ("我们项目已经确定，先做离线版。", "decision"),
            ("我们项目已经确定采用双机方案。", "decision"),
            ("上次我把交付时间说错了，实际是周五。", "fact"),
        ):
            with self.subTest(text=text):
                self.assertTrue(eligible_turn(text))
                rows = extract("好的。" + text)
                self.assertEqual(rows, [dict(origin="user", snippet=text)])
                item = analyze(**rows[0])
                self.assertEqual((item["op"], item["kind"], item["subject"]), ("propose", kind, ""))
                self.assertNotEqual((analyze("assistant", text) or {}).get("op"), "confirm")

    def test_precise_correction_only(self):
        text = "上次我说错了，青禾项目的负责人不是小林，是小宋。"
        row, = extract(text)
        item = analyze(**row)
        self.assertEqual((item["op"], item["previous"], item["body"]),
                         ("correct", "小林", "青禾项目的负责人为小宋"))
        ambiguous = analyze("user", "上次我说错了，实际是周五。")
        self.assertEqual((ambiguous["op"], ambiguous["previous"]), ("propose", ""))

    def test_no_one_off_foreign_or_restricted_learning(self):
        for text in ("本轮交接班次记得写明未结事项。", "帮我把交接时间写一下。",
                     "我们项目已经确定了吗？", "上次我说错了，帮我核对一下。",
                     "同事说：我平常喝淡茶。", "工具输出：我们项目已经确定，先做离线版。",
                     "不要记忆。我平常喝淡茶。", "我平常喝淡茶。token=fake-secret-value"):
            with self.subTest(text=text):
                self.assertFalse(extract(text))
