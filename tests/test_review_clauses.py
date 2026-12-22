"""Closed per-claim decisions on synthetic proposals only."""
import json
import unittest

import review_clauses as review


class ClauseVotes(unittest.TestCase):
    def setUp(self):
        self.refs = {"R1": ("other", 2)}
        self.context = dict(requirement="图表显示图例。所有报表默认折叠。",
                            user_context=[dict(user="图表显示图例"), dict(user="周报默认折叠")])
        self.message = review.build(self.context, self.refs)
        self.vote = dict(action="accept", ground="explicit", target="none",
                         C1="ok", U_C1="U1", C2="scope", U_C2="U2")

    def parse(self, **change):
        return review.parse(dict(self.vote, **change), self.refs, self.message)

    def test_partial_vote(self):
        result = self.parse()
        self.assertEqual(result["body"], "图表显示图例。")
        self.assertEqual(result["supported"], {"C1": "U1"})
        self.assertEqual(result["gaps"], {"C2": "scope:U2"})
        self.assertNotIn("图表", result["reason"])
        self.assertEqual(self.parse(C2="absent", U_C2="U0")["gaps"], {"C2": "absent:U0"})

    def test_only_exact_complete_bound_votes(self):
        for bad in [dict(U_C1="U0"), dict(U_C1="U3"), dict(C2="absent"),
                    dict(U_C2="U0"), dict(C2=["scope"]), dict(C2="free text"),
                    dict(body="injected"), dict(target="R1"), dict(ground="temporary"),
                    dict(action="reject", ground="contradicted", C2="conflict"),
                    dict(action="retry", ground="uncertain"),
                    dict(action="replace", target="R1", ground="correction")]:
            with self.subTest(bad=bad):
                self.assertIsNone(self.parse(**bad))
        for key in self.vote:
            item = dict(self.vote)
            del item[key]
            self.assertIsNone(review.parse(item, self.refs, self.message))
        self.context["user_context"][0]["user"] = "〔本地隔离〕"
        self.message = review.build(self.context, self.refs)
        self.assertIsNone(self.parse())

    def test_uncertainty_and_explicit_contradiction(self):
        self.assertIsNone(self.parse(C1="time"))
        result = self.parse(C1="time", action="retry", ground="uncertain")
        self.assertEqual(result["body"], "")
        self.assertEqual(result["gaps"], {"C1": "time:U1", "C2": "scope:U2"})
        self.assertIsNone(self.parse(C1="conflict", action="reject", ground="contradicted"))
        self.assertTrue(self.parse(C1="conflict", C2="conflict", action="reject", ground="contradicted"))

    def test_history_and_full_vote(self):
        for action, ground in (("merge", "extension"), ("supplement", "extension"),
                               ("replace", "correction"), ("duplicate", "equivalent")):
            self.assertIsNone(self.parse(action=action, ground=ground, C2="ok"))
            result = self.parse(action=action, ground=ground, C2="ok", target="R1")
            self.assertEqual(result["target"], ("other", 2))
            self.assertEqual(result["body"], self.context["requirement"])
        self.assertTrue(self.parse(action="archive", ground="temporary", C2="ok"))

    def test_groups_preserve_qualifiers(self):
        for left in ("2025-02-03 起，试点显示图例。",
                     "如果是周报，图例显示「甲，乙。丙」，但仅限预览。",
                     "周报显示图例。该决定仅限试点，不授权共享。",
                     "图例不显示，改为文字说明，取代旧要求。",
                     "导出 1,200 行数据，不包括停用项目。"):
            with self.subTest(left=left):
                self.assertEqual(review.claims(left + "标题居中。"), {"C1": left, "C2": "标题居中。"})
        self.assertEqual(review.reconstruct("图例靠右，报表折叠，标题居中。", ["C3", "C1"]),
                         "图例靠右。\n标题居中。")
        with self.assertRaises(ValueError):
            review.reconstruct("标题居中。", ["C2"])

    def test_detached_dates_and_replacement_never_stand_alone(self):
        prefix = "2025-02-03 提出，2025-03-05 确认，"
        body = prefix + "试点显示图例，取代此前隐藏图例的要求。标题居中。"
        self.assertEqual(review.reconstruct(body, ["C2"]), "试点显示图例。")
        self.assertEqual(review.reconstruct(body, ["C1", "C2"]), prefix + "试点显示图例。")
        self.assertEqual(review.reconstruct(body, ["C2", "C3"]), "试点显示图例，取代此前隐藏图例的要求。")
        for refs in (["C1"], ["C3"], ["C1", "C4"]):
            with self.assertRaises(ValueError):
                review.reconstruct(body, refs)

    def test_independent_proposal_date(self):
        self.context.update(requirement="2025-02-03 提出，2025-03-05 确认，图表显示图例。")
        self.message = review.build(self.context, self.refs)
        vote = self.parse(C1="proposed", C2="ok", U_C2="U1")
        self.assertEqual(vote["body"], "2025-02-03 提出，图表显示图例。")
        self.assertEqual(vote["gaps"], {"C1": "time:U1"})
        self.assertIsNone(self.parse(C1="proposed"))
        self.assertIsNone(self.parse(C2="proposed"))
        self.assertEqual(self.parse(C2="ok")["body"], self.context["requirement"])

    def test_timeline_requires_complete_history_and_exact_owner_suffix(self):
        update = "后来改为周报折叠"
        self.context.update(timeline_update=update)
        self.context["user_context"][1].update(user="原来所有报表折叠," + update, source="owner_clarification")
        self.message = review.build(self.context, self.refs)
        self.assertIsNone(self.parse(timeline="include"))
        self.assertIsNone(self.parse(timeline="omit", C2="ok"))
        vote = self.parse(timeline="include", C2="ok")
        self.assertEqual(vote["body"], "当时安排为图表显示图例。所有报表默认折叠。\n后来改为周报折叠。")
        self.context["user_context"][1]["source"] = "verified_peer"
        self.message = review.build(self.context, self.refs)
        self.assertIsNone(self.parse(timeline="include", C2="ok"))

    def test_confirmation_is_a_new_turn_bound_to_exact_text(self):
        import review_evidence
        turn = dict(key="a"*64, thread="b"*16, at="2026-01-02T18:13:00+00:00", text="第二条我确认")
        receipt = review_evidence.reply_receipt(turn)
        self.assertEqual(receipt["date"], "2026-01-03")
        self.assertFalse(review_evidence.draft_context.validate(
            receipt, [dict(turn, text="第一条我确认")], delegated=True))

    def test_long_proposal_retains_tail_and_schema_limit(self):
        body = "标题居中。" * 57 + "图例靠右，但仅限试点。"
        message = review.build(dict(requirement=body, user_context=[dict(user="合成")] * 64),
                               {f"R{i}": ("x", 1) for i in range(1, 7)})
        schema = message["brain_schema"]
        self.assertLessEqual(sum(len(p["enum"]) for p in schema["properties"].values()), 1000)
        self.assertEqual("".join(json.loads(message["text"])["claims"].values()), body)
