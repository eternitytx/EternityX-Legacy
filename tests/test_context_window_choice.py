"""Legal passage selection with tied evidence and synthetic local data only."""
from test_retrieval_v2 import RetrievalFixture
import automatic


class WindowChoice(RetrievalFixture):
    def check_quote(self, body, expected):
        self.save("松涛港值班", body)
        packet = self.store.context(self.codex, "松涛港值班")
        item, = packet["items"]
        quote = item["content"].strip("…")
        self.assertIn(quote, body)
        self.assertIn(expected, quote)
        self.assertLessEqual(len(item["content"]), 500)
        self.assertLessEqual(len(packet["text"]), 1600)
        self.assertLessEqual(automatic.estimated_tokens(packet["text"]), 1200)
        return quote

    def test_remote_rule_can_travel_with_equal_evidence(self):
        body = ("- 松涛港值班按旧表轮换。\n" + "- 整理物料清单。\n" * 65
                + "- 松涛港值班交接时核对船号，双方登记确认。\n- 松涛港值班仅限持证人员。")
        quote = self.check_quote(body, "交接时核对船号")
        self.assertIn("仅限持证人员", quote)
        self.assertNotIn("按旧表轮换", quote)

    def test_alternative_keeps_attached_condition_and_evidence(self):
        claim = "- 松涛港值班交接时核对船号。\n  依据：交接回执。\n- 松涛港值班仅限持证人员。"
        body = "- 松涛港值班使用对讲机。\n" + "- 整理物料清单。\n" * 65 + claim
        self.assertEqual(self.check_quote(body, claim), claim)

    def test_second_section_keeps_description_and_receipt(self):
        lead = "## 松涛港值班\n本节记录夜班的交接办法。\n- 对照表格签字。\n  依据：夜间值守回执。"
        body = ("## 物资\n" + "- 整理全部物料，不得遗失。\n" * 52 + lead +
                "\n- 灯塔使用蓝光。\n## 停车区域\n车辆一律靠右登记。")
        quote = self.check_quote(body, lead)
        self.assertNotIn("停车区域", quote)

    def test_tied_prose_preserves_a_whole_qualified_paragraph(self):
        block = "松涛港值班使用纸质台账。仅限白班。依据为交接回执。"
        body = "松涛港值班使用对讲机。" + "归档材料。" * 120 + "\n\n" + block
        self.check_quote(body, block)

    def test_never_switch_to_a_bare_constraint_or_a_retraction(self):
        prefix = "- 松涛港值班白天开放。\n" + "- 整理物料清单。\n" * 65
        for ending in ("- 松涛港值班仅限持证人员。", "- 松涛港值班。\n- 松涛港值班仅限持证人员。", "- 松涛港值班不开放。",
                       "- 松涛港值班记录统一归档。\n- 更正：松涛港值班已取消。"):
            self.save("松涛港值班", prefix + ending)
        self.assertFalse(self.store.context(self.codex, "松涛港值班")["items"])

    def test_tight_packet_uses_a_shorter_complete_peer(self):
        gate = automatic.ContextGate(None, "松涛港值班", {})
        claim = "- 松涛港值班交接时核对船号。\n  依据：交接回执。"
        body = "- 松涛港值班巡查沿岸，" + "核对货物，" * 76 + "登记台账。\n" + "- 登记物料。\n" * 40 + claim
        row = dict(id="later", title="松涛港值班", revision=1, kind="fact",
                   client="Studio", updated="2026-01-01", body=body)
        for i in range(2):
            gate._pack(gate._measure(dict(row, id=str(i)), "船班登记。" * 76))
        self.assertIsNone(gate._measure(row, body.splitlines()[0]))
        bounds = gate._list_window(row, 0)
        self.assertEqual(body[slice(*bounds)], claim)
        self.assertIsNotNone(gate._measure(row, automatic.excerpt_at(body, *bounds)))

    def test_do_not_substitute_a_different_subject(self):
        body = ("- 松涛港值班桥面检测白天开放。\n" + "- 整理物料清单。\n" * 65
                + "- 松涛港值班交接时核对船号。\n- 松涛港值班桥面检测不开放。")
        self.save("松涛港值班", body)
        self.assertFalse(self.store.context(self.codex, "松涛港值班桥面检测")["items"])
