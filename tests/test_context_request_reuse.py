"""Only request-local parsing and measurement can be reused."""
import unittest
from unittest.mock import patch

import automatic as auto


class RequestReuse(unittest.TestCase):
    def test_ranked_list_and_final_admission_share_exact_work(self):
        body = "- 海湾巡检登记样本。\n" * 80
        row = dict(id="a"*32, revision=1, title="海湾巡检", body=body,
                   client="Studio", kind="entity", updated="2026-01-01")
        gate = auto.ContextGate(None, "海湾巡检", {})
        gate._pack(gate._measure(dict(row, id="b"*32), "首份资料。"))
        with patch.object(auto, "_list_entries", wraps=auto._list_entries) as parse, \
                patch.object(auto, "render_context", wraps=auto.render_context) as render:
            bounds = gate._ranked_source(row, {}, None, None, lambda: (0, 498))
            self.assertIsNotNone(bounds)
            self.assertEqual(len(gate._entries(body)), 80)
            span = auto.excerpt_at(body, *bounds)
            measured = gate._measure(row, span)
            self.assertEqual((parse.call_count, render.call_count), (1, 1))
            gate._pack(measured)
            self.assertEqual(measured[1], auto.render_context(gate.packed)["text"])
            self.assertEqual(measured[2], auto.estimated_tokens(measured[1]))
            gate._measure(row, span)
            gate._measure(dict(row, revision=2), span)
            self.assertEqual(render.call_count, 4)
            other = auto.ContextGate(None, "海湾巡检", {})
            other._entries(body)
            other._measure(dict(row, revision=2), span)
            self.assertEqual((parse.call_count, render.call_count), (2, 5))
            for _ in range(2):
                self.assertIsNone(other._measure(row, "长" * 1201))
            self.assertEqual(render.call_count, 6)
