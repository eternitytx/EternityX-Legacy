"""Synthetic authorized snapshots. No database, dispatch, external identities or files."""
from copy import deepcopy
from datetime import datetime
from unittest import TestCase

import astra_evolution
import evolution
from test_astra_evolution import card, daily, linked, snapshot


def history(*items, plans=None, reviews=()):
    return snapshot(*items, plans=plans, reviews=reviews)["facts"]


def candidates(*items, plans=None, reviews=()):
    return astra_evolution.fact_candidates({c["id"]: c for c in items}, plans or {}, reviews=reviews)


def learned(uid, text, subject, day="2025-01-06", op="correct"):
    c = card(uid, text)
    c.pop("astra")
    c.update(body=text, learning=dict(origin="user", op=op, subject=subject, approved=False))
    stamp = int(datetime.fromisoformat(day + "T00:15").replace(tzinfo=evolution.ZONE).timestamp())
    c["event"].update(source="learning", action="update", source_event="learn-" + uid, occurred=stamp)
    return c


class FactHistory(TestCase):
    def setUp(self):
        self.a = card("a", "2025-01-01 图册导出格式为SVG。")
        self.b = card("b", "2025-01-03 图册导出格式从SVG改为PDF。", role="纠正")
        self.c = card("c", "2025-01-05 图册导出格式为PNG。")

    def test_whole_chain_retains_anchors_without_copying_values(self):
        a, b = self.a, self.b
        b["revision"] = b["event"]["revision"] = 3
        n = len(b["astra"]["quote"])
        b["astra"]["span"] = [7, 7+n, 10+n]
        items = [a, b, card("d", "2025-01-06 重申：图册导出格式仍为PDF。"),
                 card("e", "2025-01-07 补充：图册导出格式为PDF，另需保留页码。"),
                 card("f", a["astra"]["quote"])]
        original = deepcopy(items)
        result, = history(*items, plans=linked(*items))
        self.assertEqual(history(*reversed(items), plans=linked(*items)), [result])
        self.assertEqual(items, original)
        self.assertEqual((result["project"], result["subject"], result["attribute"]), ("青松", "图册导出", "格式"))
        self.assertEqual(result["status"], "current")
        self.assertFalse(result["pending"])
        self.assertEqual([r["kind"] for r in result["refs"]],
                         ["initial", "duplicate", "change", "reaffirm", "supplement"])
        self.assertEqual(result["refs"][0]["valid_to"], "2025-01-03")
        current = result["current"]
        self.assertEqual((current["id"], current["revision"], current["evidence"], current["span"]),
                         ("b", 3, 2, b["astra"]["span"]))
        self.assertEqual((current["valid_from"], current["valid_to"]), ("2025-01-03", ""))
        for hidden in ("SVG", "PDF", "页码", "source-", "非公开", "import", "图册导出格式为"):
            self.assertNotIn(hidden, str(result))

    def test_withdrawal_requires_exact_scope_and_target(self):
        for text in ("撤销图册导出格式为PDF的规定", "图册导出格式为PDF的规则已撤回",
                     "图册导出格式不再使用PDF", "图册导出格式已作废"):
            with self.subTest(text=text):
                result, = history(self.a, self.b, card("c", "2025-01-08 " + text))
                self.assertEqual(result["status"], "withdrawn")
                self.assertIsNone(result["current"])
                self.assertEqual(result["refs"][1]["valid_to"], "2025-01-08")
                self.assertEqual(result["refs"][2]["kind"], "withdraw")
        wrong = card("c", "2025-01-08 撤销图册导出格式为SVG的规定")
        result, = history(self.a, self.b, wrong)
        self.assertEqual(result["status"], "conflict")
        self.assertFalse(result["refs"][1]["valid_to"])
        self.assertIsNone(result["current"])

    def test_history_source_dates_and_arrival_order_never_prove_replacement(self):
        a = card("a", "图册导出格式为SVG。", source_date="2023-12-10")
        b = card("b", "图册导出格式改为PDF。", source_date="2025-01-03", role="纠正")
        b["event"].update(occurred=99, received=999, seq=100)
        result, = history(a, b)
        self.assertIsNone(result["current"])
        self.assertEqual(result["status"], "conflict")
        self.assertEqual({r["date_basis"] for r in result["pending"]}, {"source"})
        self.assertTrue(all(not r["valid_from"] and not r["valid_to"] for r in result["refs"]))
        exact = card("0", "图册导出格式从SVG改为PDF。")
        result, = history(a, exact)
        self.assertEqual(result["current"]["id"], "0")
        self.assertFalse(result["current"]["valid_from"])

    def test_ambiguity_and_disagreement_remain_pending_even_after_daily_acceptance(self):
        for b in (card("b", "2025-01-01 图册导出格式改为PDF。"),
                  card("b", "2025-01-07 图册导出格式从PNG改为PDF。"),
                  card("b", "2025-01-07 图册导出格式为PDF。")):
            result, = history(self.a, b, reviews=[daily(state="accepted")])
            self.assertEqual(result["status"], "conflict")
            self.assertIsNone(result["current"])
            self.assertEqual([r["review"] for r in result["pending"]], ["accepted", "accepted"])
        result, = history(self.a, self.b, reviews=[daily("conflict", "accepted")])
        self.assertIsNone(result["current"])
        self.assertEqual(len(result["pending"]), 2)
        for state in ("rejected", "undone"):
            self.assertFalse(history(self.a, self.b, reviews=[daily(state=state)]))
            self.assertFalse(candidates(self.a, self.b, reviews=[daily(state=state)]))

    def test_correction_beats_repeated_contrary_statements_without_erasing_them(self):
        b = self.b
        b["fact_review"] = dict(id="b", revision=1, state="corrected")
        result, = history(self.a, b, self.c, card("d", "2025-01-08 图册导出格式改为PNG。"),
                          card("e", "2025-01-09 图册导出格式为PNG。"))
        self.assertEqual(result["current"]["id"], "b")
        self.assertEqual(result["current"]["review"], "corrected")
        self.assertEqual({r["id"] for r in result["pending"]}, {"c", "d", "e"})
        for patch in (dict(state="rejected"), dict(state="undone"), dict(id="c"), dict(revision=0)):
            altered = dict(b, fact_review=dict(b["fact_review"], **patch))
            self.assertFalse(history(self.a, altered))
        # A semantic tag alone cannot assert an owner decision.
        b.pop("fact_review")
        result, = history(self.a, b, self.c)
        self.assertIsNone(result["current"])

    def test_equal_day_manual_corrections_do_not_use_an_id_tiebreak(self):
        a = learned("a", "图册导出的格式为PNG。", "图册导出的格式")
        b = learned("b", "图册导出的格式为PDF。", "图册导出的格式")
        result, = history(b, a)
        self.assertEqual(result["status"], "conflict")
        self.assertIsNone(result["current"])
        self.assertEqual({r["id"] for r in result["pending"]}, {"a", "b"})
        self.assertEqual(history(a, b), [result])
        later = learned("c", "图册导出的格式为PDF。", "图册导出的格式", day="2025-01-09")
        result, = history(a, later)
        self.assertEqual(result["current"]["id"], "c")
        self.assertEqual(result["refs"][0]["valid_to"], "2025-01-09")

    def test_historical_receipt_kind_and_explicit_date_ranges(self):
        a = card("a", "2024-01-01至2024-01-31 图册导出格式为PDF。")
        b = card("b", "2024-02-01至2024-02-29 图册导出格式为SVG。")
        a["kind"] = b["kind"] = "experience"
        result, = history(a, b)
        self.assertEqual(result["status"], "historical")
        self.assertIsNone(result["current"])
        self.assertEqual([r["valid_to"] for r in result["refs"]], ["2024-02-01", "2024-03-01"])
        disputed = [daily("conflict", "accepted"), daily("neighbor", "accepted")]
        result, = history(self.a, self.b, reviews=disputed)
        self.assertIsNone(result["current"])

    def test_verified_learning_correction_uses_occurrence_in_shanghai(self):
        user = learned("manual", "图册导出的格式为PNG。", "图册导出的格式")
        contrary = card("d", "2025-01-08 图册导出格式改为JPEG。")
        result, = history(self.a, user, contrary)
        self.assertEqual((result["current"]["id"], result["current"]["date_basis"]), ("manual", "event"))
        self.assertEqual((result["current"]["date"], result["current"]["review"]), ("2025-01-06", "corrected"))
        self.assertEqual(result["refs"][0]["valid_to"], "2025-01-06")
        self.assertEqual([r["id"] for r in result["pending"]], ["d"])
        for patch in (dict(origin="assistant"), dict(subject="其他主题"), dict(op="propose"), dict(op="forget")):
            self.assertFalse(history(self.a, dict(user, learning=dict(user["learning"], **patch))))
        for patch in (dict(source="system"), dict(source_event=""), dict(occurred=0)):
            self.assertFalse(history(self.a, dict(user, event=dict(user["event"], **patch))))
        other = card("other", "2025-02-03 图册导出格式为PDF。", domain="数据与报表")
        self.assertFalse(history(self.a, other, user))

    def test_same_subject_different_property_role_branch_or_scope(self):
        a = self.a
        for other in (card("b", "2025-01-03 图册导出字号为12。"),
                      card("b", "2025-01-03 图册导出默认格式为PDF。"),
                      card("b", "2025-01-03 青松图册导出格式为PDF。"),
                      card("b", "2025-01-03 图册导出格式为PDF。", role="偏好")):
            self.assertFalse(history(a, other))
            self.assertFalse(candidates(a, other))
        for kw in (dict(domain="数据与报表"), dict(applies="业务规范"), dict(project_hint="青松"),
                   dict(branch="dev"), dict(owner="other"), dict(subject="格式")):
            b = card("b", "2025-01-03 图册导出格式改为PDF。", **kw)
            self.assertFalse(history(a, b))
            self.assertFalse(candidates(a, b))
        plans = linked(a, self.b)
        plans["b"]["project"]["name"] = "蓝鲸"
        self.assertFalse(history(a, self.b, plans=plans))
        self.assertFalse(candidates(a, self.b, plans=plans))

    def test_no_temporary_protected_expired_stale_or_repeated_origin(self):
        a, b = self.a, self.b
        for patch in (dict(local_only=True), dict(labels_only=True), dict(period="阶段性"),
                      dict(period="已废弃"), dict(masked=True), dict(review="review"),
                      dict(lifecycle="expired"), dict(restricted=True), dict(evidence=0),
                      dict(origin_id="source-a"), dict(origin_id=""), dict(isolated=True),
                      dict(branch_verified=False), dict(span=[0, 3, 4]), dict(revision=8)):
            bad = dict(b, astra=dict(b["astra"], **patch))
            self.assertFalse(history(a, bad), patch)
            self.assertFalse(candidates(a, bad), patch)
        for patch in (dict(steps=["hold"]), dict(model="rejected"), dict(model="pending"),
                      dict(project=dict(name="青松", state="candidate"))):
            self.assertFalse(history(a, b, plans={"b": patch}))
            self.assertFalse(candidates(a, b, plans={"b": patch}))
        a["event"]["source_event"] = b["event"]["source_event"] = "one-copy"
        self.assertFalse(history(a, b))
        self.assertFalse(candidates(a, b))

    def test_ambiguous_or_unconfirmed_expression_is_never_a_value(self):
        for text in ("本次图册导出格式为PNG", "图册导出格式暂时改为PNG", "图册导出格式可能改为PNG",
                     "图册导出格式不是SVG", "图册导出格式改为PNG或PDF", "图册导出格式不再是SVG而是PDF",
                     "图册导出格式为SVG，外部使用PDF", "图册导出格式应当改为PDF", "图册导出格式为PDF仅限测试"):
            self.assertFalse(history(self.a, card("b", "2025-01-03 " + text)), text)

    def test_candidate_requires_concrete_scope_and_no_outstanding_or_past_review(self):
        b = card("b", "2025-02-03 图册导出格式统一选用PDF。")
        self.assertFalse(history(self.a, b))
        pair, = candidates(self.a, b)
        self.assertEqual((pair["subject"], pair["attribute"], pair["kind"]), ("图册导出", "格式", "related"))
        self.assertEqual([r["id"] for r in pair["refs"]], ["a", "b"])
        self.assertNotIn("PDF", str(pair))
        self.assertNotIn("SVG", str(pair))
        for state in ("pending", "accepted", "rejected", "undone"):
            self.assertFalse(candidates(self.a, b, reviews=[daily(state=state)]))
        self.assertFalse(candidates(self.a, card("b", "图册导出完成开发。")))
        self.assertFalse(candidates(self.a, card("b", self.a["astra"]["quote"])))
        stale = daily(state="rejected")
        stale["refs"][0]["revision"] = 8
        self.assertTrue(candidates(self.a, b, reviews=[stale]))

    def test_explicit_windows_and_future_events(self):
        a = card("a", "自2024-01-03起，图册导出格式为SVG，有效至2024-02-29。", period="历史状态")
        b = card("b", "2024年3月1日，图册导出格式为PDF。")
        future = card("c", "2999-01-01 图册导出格式改为PNG。")
        result, = history(a, b, future)
        self.assertEqual(result["refs"][0]["valid_from"], "2024-01-03")
        self.assertEqual(result["refs"][0]["valid_to"], "2024-03-01")
        self.assertEqual(result["current"]["id"], "b")
        self.assertEqual([r["id"] for r in result["pending"]], ["c"])
        self.assertFalse(history(a, card("d", "自2024-04-03起，图册导出格式为PNG，有效至2024-02-29。")))
