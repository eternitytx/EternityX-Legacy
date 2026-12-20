"""Parallel free-form instructions must keep their own scopes."""
from test_retrieval_v2 import RetrievalFixture


class ProseRules(RetrievalFixture):
    def test_distinct_free_form_rules(self):
        text = ("- 单据复核须在晨会前完成，签字归档。\n" + "- 库区地面每周清扫。\n"*56
                + "- 包装材料不可露天存放。")
        self.save("班组制度", text)
        item, = self.store.context(self.codex, "单据复核")["items"]
        self.assertIn("签字归档。", item["content"])
        self.assertIn(item["content"].strip("…"), text)

    def test_cross_reference_and_retraction_still_bind(self):
        prefix = "- 单据复核须在晨会前完成，签字归档。\n" + "- 库区地面每周清扫。\n"*56
        for ending in ("下雨时不得签字。", "包装材料不可按上述规定存放。", "月末晨会不得照此执行。",
                       "所有作业必须先获批。", "更正，原安排作废。", "单据复核仅限工作日。"):
            self.save("班组制度", prefix + "- " + ending)
        self.assertFalse(self.store.context(self.codex, "单据复核")["items"])

    def test_ranked_profile_stops_at_complete_boundaries(self):
        claim = "- 珊瑚归档按年度建册，统一检查页码。\n"
        near = "- 写字台摆放图册。\n"*41
        remote = "- 文印机不要连接访客网络。" + "核对网口。" * 68
        text = claim + near + remote
        for kind in ("preference", "experience", "entity"):
            saved = self.save("珊瑚归档", text, kind=kind)
            item, = self.store.context(self.codex, "珊瑚归档", 1)["items"]
            self.assertIn(item["content"].strip("…"), text)
            self.assertIn("建册", item["content"])
            self.assertNotIn("文印机", item["content"])
            self.assertTrue(item["content"].endswith("\n…"))
            self.save("珊瑚归档", text, kind=kind, id=saved["id"], revision=1, status="archived")

    def test_reference_catalogue_does_not_override_an_objection(self):
        prefix = "- 单据复核须在晨会前完成，签字归档。\n" + "- 库区地面每周清扫。\n"*56
        for ending in ("下雨时不得签字。", "月末晨会不得照此执行。", "禁止单据复核。",
                       "更正，原安排作废。", "单据复核仅限工作日。", "所有作业必须先获批。"):
            self.save("班组制度", prefix + "- " + ending, kind="preference")
        self.assertFalse(self.store.context(self.codex, "单据复核")["items"])
