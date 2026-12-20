"""Local, deliberately colliding long documents. No host or external corpus."""
from adapters.recall.client import _validated_text
import automatic
import context_preview
from test_retrieval_v2 import RetrievalFixture


class Coverage(RetrievalFixture):
    def packet(self, query="海盐取样"):
        packet = self.store.context(self.codex, query, 4)
        self.assertEqual(_validated_text(packet, automatic=True), packet["text"])
        self.assertLessEqual(len(packet["text"]), 1600)
        self.assertLessEqual(automatic.estimated_tokens(packet["text"]), 1200)
        self.assertTrue(all(len(i["content"]) <= 500 for i in packet["items"]))
        return packet

    def test_crowded_qualified_paragraphs_keep_four_sources(self):
        bodies = {}
        with self.store.db(True) as db:
            for i in range(72):
                claim = f"海盐取样第{i}组在西岸采集。仅限退潮后，证据见采样簿第{i}页。"
                body = claim + "\n\n" + "器材入库逐一检查并登记。" * 36
                note = self.store.save(self.owner, dict(title=f"海盐取样第{i}组", body=body), transaction=db)
                bodies[note["id"]] = claim
        packet = self.packet()
        call = self.call()
        self.assertGreaterEqual(call["trace"]["candidates"], 60)
        self.assertEqual(len(packet["items"]), 4)
        for item in packet["items"]:
            self.assertIn(bodies[item["id"]], item["content"])
        preview = context_preview.preview(self.store, self.owner, call["id"])
        self.assertEqual([r["content"] for r in preview["items"]], [r["content"] for r in packet["items"]])
        self.assertFalse(self.packet("红色冷柜")["items"])

    def test_correction_beyond_sliding_window_never_becomes_positive(self):
        self.save("海盐取样", "海盐取样确定在东岸。" + "沿途清点器材。" * 94 + "更正，东岸方案已取消。")
        self.save("海盐取样", "海盐取样确定在南岸。" + "沿途清点器材。" * 94 + "暂缓执行。")
        safe = self.save("海盐取样", "海盐取样在北岸。")
        self.assertEqual([i["id"] for i in self.packet()["items"]], [safe["id"]])

    def test_duplicate_full_claim_has_one_slot_but_different_subjects_survive(self):
        for suffix in ("说明", "规则", "指引"):
            self.save("海盐取样" + suffix, "海盐取样每天清晨登记潮位。")
        self.save("北岸海盐取样", "海盐取样每天清晨登记潮位。")
        self.save("海盐取样规则", "海盐取样每天傍晚再复核。")
        packet = self.packet()
        self.assertEqual(len(packet["items"]), 3)
        self.assertIn("北岸海盐取样", packet["text"])
        self.assertIn("傍晚", packet["text"])
        self.assertEqual(self.call()["trace"]["repeated"], 2)

    def test_dated_receipts_near_end_and_mismatched_day(self):
        for i in range(6):
            self.save(f"港湾巡查{i}", "设备请归还库房。" * 49 + "\n\n"
                      + f"2026-04-26 港湾巡查第{i}组完成东岸勘察。仅限岸边，回执已归档。")
        packet = self.packet("2026-04-26 港湾巡查")
        self.assertEqual(len(packet["items"]), 4)
        self.assertTrue(any(i["content"].startswith("…2026-04-26 港湾巡查") for i in packet["items"]))
        for item in packet["items"]:
            self.assertIn("2026-04-26 港湾巡查", item["content"])
            self.assertTrue(item["content"].endswith("仅限岸边，回执已归档。"))
        self.assertFalse(self.packet("2026-04-27 港湾巡查")["items"])
