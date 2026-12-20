"""Read-only decision replacement annotations through the actual Studio route."""
import unittest

import test_record_history as base


class DecisionChanges(unittest.TestCase):
    def setUp(self):
        self.history = base.HistoryTests()
        self.addCleanup(self.history.doCleanups)
        self.history.setUp()

    def save(self, old=None, body="决定采用甲方案。", **fields):
        return self.history.save(old, **(dict(title="数据存储方案", kind="decision", body=body) | fields))

    def test_body_evidence_and_contiguous_chain(self):
        one = self.save()
        two = self.save(one, "放弃甲方案，改用乙方案。原因：甲方案无法离线运行。")
        three = self.save(two, "由乙方案改为丙方案。", record=dict(base.META, evidence="因为乙方案维护成本过高。"))
        current, prior, original = self.history.items(three)
        self.assertEqual(current["decision_change"], dict(previous_revision=2,
                         field="evidence", reason="因为乙方案维护成本过高。"))
        self.assertEqual(prior["decision_change"], dict(previous_revision=1,
                         field="body", reason="原因：甲方案无法离线运行。"))
        self.assertNotIn("decision_change", original)
        self.assertEqual(self.history.items(three), [current, prior, original])
        self.assertNotIn("decision_change", str(self.history.client.get("/v1/dossier").json()))

    def test_inline_exact_sentence_and_previous_decision(self):
        old = self.save(body="确认采用方案 A。")
        quote = "放弃此前决定，改用方案 B，因为旧接口已停止维护。"
        latest = self.save(old, quote)
        self.assertEqual(self.history.items(latest)[0]["decision_change"],
                         dict(previous_revision=1, field="body", reason=quote))

    def test_no_inference_from_wording_revision_or_ambiguous_reason(self):
        for text in (
            "决定采用乙方案。原因：成本更低。",
            "放弃甲方案，改用乙方案。",
            "放弃丙方案，改用乙方案。原因：成本更低。",
            "放弃甲方案，改用甲方案。原因：测试通过。",
            "如果放弃甲方案，改用乙方案。原因：成本更低。",
            "放弃甲方案，改用乙方案。原因：未知。",
            "放弃甲方案，改用乙方案。原因：成本更低。原因：加载更快。",
            "放弃甲方案，改用乙方案。另一个需求延期。原因：资源不足。",
            "放弃甲方案，改用乙方案。原因：" + "长度超限" * 45 + "。",
        ):
            with self.subTest(text=text[:30]):
                latest = self.save(self.save(), text)
                self.assertNotIn("decision_change", self.history.items(latest)[0])

    def test_gap_and_ineligible_versions(self):
        replacement = "放弃甲方案，改用乙方案。原因：成本更低。"
        for changes in (dict(record=dict(base.META, branch="Dev")), dict(record=None),
                        dict(record=dict(base.META, topic="他项")), dict(status="draft"),
                        dict(status="archived"), dict(record=dict(base.META, stage="proposed"))):
            with self.subTest(changes=changes):
                mid = self.save(self.save(), **changes)
                self.assertNotIn("decision_change", self.history.items(self.save(mid, replacement))[0])
        old = self.save()
        draft = self.save(old, replacement, status="draft")
        self.assertNotIn("decision_change", self.history.items(draft)[0])
