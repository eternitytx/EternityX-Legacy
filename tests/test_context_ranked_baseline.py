"""A structural tie cannot revoke an independently admissible ranked quote."""
from unittest.mock import patch

import automatic
from ranking import excerpt_at, excerpt_bounds
from test_retrieval_v2 import RetrievalFixture


def ordinary():
    for mark in ("- ", "• ", "1、"):
        for word in ("无边框", "不同色系", "未漂白棉纸"):
            yield "".join(f"## 试样{j}\n" + "".join(
                mark + f"雾杉手册装帧第{i}册选用{word}。" + "正文左对齐，逐页核对。" * 6 + "核对样张。\n"
                for i in range(4)) for j in range(3))


class RankedBaseline(RetrievalFixture):
    def test_neutral_sibling_terms_do_not_suppress_original(self):
        for body in ordinary():
            with self.subTest(start=body[:30]):
                row = self.save("雾杉手册", body, kind="entity")
                try:
                    packet = self.store.context(self.codex, "雾杉手册装帧", 1)
                    item, = packet["items"]
                    self.assertEqual(item["id"], row["id"])
                    self.assertIn(item["content"].strip("…"), body)
                    self.assertIn("正文左对齐", item["content"])
                finally:
                    self.save("雾杉手册", body, kind="entity", id=row["id"], revision=1, status="archived")

    def test_unrecognized_layout_retains_the_ranked_quote(self):
        body = next(ordinary())
        query = "雾杉手册装帧"
        self.save("雾杉手册", body)
        with patch.object(automatic.ContextGate, "_list_window", return_value=()), \
                patch.object(automatic.ContextGate, "_card", return_value=()), \
                patch.object(automatic, "excerpt_bounds", wraps=excerpt_bounds) as ranked:
            item, = self.store.context(self.codex, query, 1)["items"]
        ranked.assert_called_once()
        expected = excerpt_at(body, *excerpt_bounds(*ranked.call_args.args, **ranked.call_args.kwargs))
        self.assertEqual(item["content"], expected)

    def test_unrecognized_layout_cannot_bypass_safety(self):
        body = next(ordinary())
        for tail in ("雾杉手册装帧不应使用。", "雾杉手册装帧不得执行。", "以上所有样式取消。", "雾杉手册装帧仅限样张。",
                     "所有样式必须先复核。", "雾杉手册装帧不再采用。", "fixture@example.invalid"):
            self.save("雾杉手册", body + "- " + tail)
        with patch.object(automatic.ContextGate, "_list_window", return_value=()):
            self.assertFalse(self.store.context(self.codex, "雾杉手册装帧", 4)["items"])
