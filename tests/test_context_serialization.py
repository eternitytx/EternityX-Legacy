"""Wire equality and budget boundaries, using only synthetic local notes."""
import json
import unittest

import automatic
import session_context
from test_retrieval_v2 import RetrievalFixture


def row(i, content='  中文  "quoted" :  ,  \\  \n尾部  '):
    return dict(id=f"{i:032x}", revision=i+1, title=f"甲  乙 {i}", excerpt=content,
                client="Studio", kind="preference", updated="2026-04-05T10:00:00Z")


class ContextWire(unittest.TestCase):
    def test_both_encodings_preserve_values_and_order(self):
        self.assertEqual(automatic.render_context([]), {"text": "", "items": []})
        for n in range(1, 5):
            records = [row(i) for i in reversed(range(n))]
            packet = automatic.render_context(records)
            items = packet["items"]
            self.assertEqual([r["id"] for r in items], [r["id"] for r in records])
            self.assertEqual([r["content"] for r in items], [r["excerpt"] for r in records])
            self.assertEqual(list(items[0]), ["id", "title", "content", "revision", "source", "kind", "updated"])
            old = automatic.NOTICE + "\n" + json.dumps(items, ensure_ascii=False)
            self.assertEqual(session_context._text(items), old)
            compact = automatic.NOTICE + "\n" + json.dumps(items, ensure_ascii=False, separators=(",", ":"))
            self.assertEqual(packet["text"], old if n == 1 else compact)
            for text in (packet["text"], old):
                self.assertEqual(json.loads(text.partition("\n")[2]), items)
            saved = 14*n-1 if n > 1 else 0
            self.assertEqual(len(old.encode()) - len(packet["text"].encode()), saved)
            self.assertEqual(automatic.estimated_tokens(old) - automatic.estimated_tokens(packet["text"]), saved)

    def test_single_correction_preserves_notice_and_original_spacing(self):
        packet = automatic.render_context([dict(row(0), _release_note="尚无上线证据")])
        self.assertEqual(packet["text"], automatic.NOTICE + "尚无上线证据。\n"
                         + json.dumps(packet["items"], ensure_ascii=False))

    def test_exact_minimum_growth_including_first_item_credit(self):
        records = [dict(id="a"*32, title="", excerpt="", revision=1, client="", kind="", updated="")] * 4
        previous = automatic.render_context(records[:1])["text"]
        for n in range(1, 4):
            text = automatic.render_context(records[:n+1])["text"]
            self.assertEqual(automatic._minimum_growth(n),
                             (len(text)-len(previous),
                              automatic.estimated_tokens(text)-automatic.estimated_tokens(previous)))
            previous = text

    def test_exact_budget_in_both_dimensions(self):
        for char, limit, measure in (("中", 1200, automatic.estimated_tokens), ("a", 1600, len)):
            gate = automatic.ContextGate(None, "合成", {})
            for i in range(2):
                gate._pack(gate._measure(row(i), char * 350))
            remaining = limit - measure(gate._measure(row(2), "")[1])
            self.assertTrue(0 < remaining < 500)
            result = gate._measure(row(2), char * remaining)
            self.assertEqual(measure(result[1]), limit)
            self.assertIsNone(gate._measure(row(2), char * (remaining+1)))
            gate._pack(result)
            self.assertTrue(gate.exhausted)
            self.assertEqual(automatic.render_context(gate.packed)["text"], result[1])


class StoreWire(RetrievalFixture):
    def test_store_and_trace_use_identical_compact_payload(self):
        for i in range(4):
            self.save(f"临江观测第{i}班", f"临江观测第{i}班在北岸  登记。")
        packet = self.store.context(self.codex, "临江观测", 4)
        self.assertEqual(len(packet["items"]), 4)
        self.assertEqual(packet["text"], automatic.NOTICE + "\n" +
                         json.dumps(packet["items"], ensure_ascii=False, separators=(",", ":")))
        trace = self.call()["trace"]
        self.assertEqual(trace["context_bytes"], len(packet["text"].encode()))
        self.assertEqual(trace["context_chars"], len(packet["text"]))
        self.assertEqual(trace["estimated_tokens"], automatic.estimated_tokens(packet["text"]))
