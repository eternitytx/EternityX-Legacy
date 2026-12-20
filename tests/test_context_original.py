"""Ordinary contiguous evidence must survive even without a winning card."""
from unittest.mock import patch

import automatic
from test_retrieval_v2 import RetrievalFixture


class OriginalPassage(RetrievalFixture):
    def test_mixed_markdown_keeps_both_claim_and_scope(self):
        claim = ("## 白鹭排版\n- 白鹭排版使用双栏，正文左对齐。\n"
                 "## 白鹭排版适用范围\n- 白鹭排版仅限纸质画册。\n  依据：样张复核单。\n")
        body = claim + "- 装订时整理纸张。\n" * 64
        self.save("画册资料", body)
        with patch.object(automatic.ContextGate, "_list_window", return_value=()) as split:
            hit, = self.store.context(self.codex, "白鹭排版")["items"]
        split.assert_not_called()
        self.assertIn(claim, hit["content"])
        self.assertIn(hit["content"].strip("…"), body)
        self.assertLessEqual(len(hit["content"]), 500)

    def test_original_preference_survives_without_card_selection(self):
        body = ("彩墨画册我喜欢米白底，封面留白。\n仅限纸质版。\n"
                + "装订前逐页核查样张。\n" * 64)
        self.save("彩墨画册习惯", body, kind="preference")
        with patch.object(automatic.ContextGate, "_card", return_value=()) as split:
            hit, = self.store.context(self.hermes, "彩墨画册")["items"]
        split.assert_not_called()
        self.assertTrue(hit["content"].startswith(body[:30]))
        self.assertIn(hit["content"].strip("…"), body)

    def test_multiple_sources_retain_full_constraints(self):
        claims = {}
        for i in range(4):
            claim = (f"## 青舟装帧\n- 青舟装帧第{i}册使用布面。\n"
                     f"## 青舟装帧适用范围\n- 青舟装帧仅限样本。\n  依据：第{i}册样张。\n")
            row = self.save(f"装订说明{i}", claim + "- 交付前核对页码。\n" * 72)
            claims[row["id"]] = claim
        packet = self.store.context(self.codex, "青舟装帧", 4)
        self.assertEqual(len(packet["items"]), 4)
        for item in packet["items"]:
            self.assertIn(claims[item["id"]], item["content"])
        self.assertLessEqual(len(packet["text"]), 1600)
        self.assertLessEqual(automatic.estimated_tokens(packet["text"]), 1200)

    def test_original_does_not_bypass_remote_denial_or_private_metadata(self):
        body = "- 白鹭排版使用双栏。\n" + "- 装订前整理纸张。\n" * 64
        for tail in ("白鹭排版不再使用双栏。", "更正，以上全部作废。", "所有项目必须等待复核。",
                     "白鹭排版仅限纸质画册。", "fixture@example.invalid"):
            self.save("画册资料", body + "- " + tail)
        self.assertFalse(self.store.context(self.codex, "白鹭排版")["items"])
