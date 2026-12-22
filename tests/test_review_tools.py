"""Investigation exposes only scoped labels and rechecked excerpts."""
import unittest
from unittest.mock import patch

import review_tools as tools


class ReviewTools(unittest.TestCase):
    def test_scope_and_match(self):
        clause = "季度报表按门店分组。"
        note = dict(id="target", body=clause + "其余不变。")
        proof = dict(id="target")
        rows = [dict(ref="R1", title="无关事项", text="表单选择"),
                dict(ref="R2", title="报表", text="每季度按门店汇总")]
        refs = {"R1": ("one", 1), "R2": ("two", 2)}
        with patch("private_review.related", return_value=(rows, refs)) as related:
            with self.assertRaises(PermissionError):
                tools.search(None, ("p", "u"), None, note, proof, "自由搜索")
            related.assert_not_called()
            out, bindings = tools.search(None, ("p", "u"), None, note, proof, clause)
            related.assert_called_once_with(None, ("p", "u"), None, note, proof, query=clause)
            self.assertEqual(bindings, {"R1": ("two", 2)})
            self.assertEqual(out, [dict(rows[1], ref="R1")])

    def test_user_only(self):
        turns = [dict(user="〔本地隔离〕", assistant_question="季度报表按门店分组"),
                 dict(user="季度报表"), dict(user="季度报表按门店分组")]
        self.assertEqual(tools.inspect_turn(turns, "季度报表按门店分组。"), ["U3", "U2"])

    def test_budget_and_binding(self):
        first = [dict(ref="R1", text="旧" * 4798)]
        refs = {"R1": ("old", 2)}
        found = [first[0], dict(ref="R2", text="超出限额"), dict(ref="R3", text="新")]
        more = dict(refs, R2=("long", 2), R3=("new", 1))
        out, targets = tools.extend(first, refs, found, more)
        self.assertEqual(targets, dict(refs, R2=("new", 1)))
        self.assertEqual(out, first + [dict(ref="R2", text="新")])
        self.assertEqual(len(first), 1)
        expanded, bound = tools.extend(first, refs, found, more, limit=12000)
        self.assertEqual([bound[r["ref"]][0] for r in expanded], ["old", "long", "new"])
        with self.assertRaises(ValueError):
            tools.extend(first, refs, found, dict(more, R1=("old", 3)))
