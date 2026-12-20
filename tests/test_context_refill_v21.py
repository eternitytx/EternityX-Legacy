"""The original ranked sources have precedence over optional reductions."""
import automatic
from test_retrieval_v2 import RetrievalFixture


class SourceOrder(RetrievalFixture):
    def test_optional_extraction_follows_full_source(self):
        primary = self.save("星海观测", "星海观测" + "观" * 485 + "。", kind="entity")
        long = self.save("星海观测指南",
                         "- 星海观测仅限使用蓝色滤镜。\n" + "- 备用设备应妥善保管。\n" * 70,
                         kind="experience")
        short = self.save("星海观测值守", "交接前核对仪器。", kind="preference")
        with self.store.db() as db:
            trace = dict(limit=4, candidates=3)
            gate = automatic.ContextGate(db, "星海观测", trace)
            gate.allowed = self.store.permission(self.codex)
            def hit(row):
                return (1., row["id"], .83, True, 0)
            self.assertTrue(gate(hit(primary)))
            self.assertFalse(gate(hit(long)))
            self.assertEqual(gate.deferred, [hit(long)])
            self.assertTrue(gate(hit(short)))
            self.assertFalse(gate.fill_spare(0))
            self.assertEqual(gate.fill_spare(2), [hit(long)])
            self.assertEqual(list(gate.rows), [r["id"] for r in (primary, short, long)])
            self.assertIn("蓝色滤镜", gate.excerpts[long["id"]])
            self.assertLessEqual(trace["estimated_tokens"], 1200)
            self.assertLessEqual(trace["context_chars"], 1600)
            self.assertEqual(trace["over_budget"], 0)

    def test_title_can_anchor_time_without_borrowing_another_price(self):
        body = "- 周末开放时间：上午九点。\n- 咖啡厅：票价 30 元。\n- 行李寄存：请向前台咨询。"
        self.save("杉林展馆", body, kind="entity")
        result = self.store.context(self.codex, "杉林展馆什么时候开放")
        self.assertIn("上午九点", result["text"])
        self.assertFalse(self.store.context(self.codex, "杉林展馆行李寄存多少钱")["items"])
