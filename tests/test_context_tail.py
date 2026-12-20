"""Synthetic crowded context packets. No host, real prompts or persisted fixtures."""

from unittest.mock import patch

from adapters.recall.client import _validated_text
import agent_tools
import automatic
import context_preview
from test_retrieval_v2 import RetrievalFixture


class TailBudgetTests(RetrievalFixture):
    def populate(self, form, matches=112, count=527):
        bodies = {}
        with self.store.db(True) as db:
            for index in range(count):
                # The synthetic encoder maps red distractors to an orthogonal vector.
                subject = "港区测绘" if index < matches else "红色器材"
                title = f"{subject}{index}号"
                line = f"- {title}核对岸线。\n  " + "采用双重参照，" * 27 + "最终选定南岸。"
                body = line + "\n- 器材记录：" + "逐项检查，" * 36 + "归还库房。"
                if form == "denied":
                    body += "\n更正，不再使用南岸。"
                if form == "long":
                    body = body.replace("。\n  ", "，").replace("。\n- ", "，")
                if form == "third":
                    body = title + "沿水道检查，" * 38 + "证据见勘测回执。"
                note = self.store.save(self.owner, dict(title=title, body=body), transaction=db)
                bodies[note["id"]] = body
        return bodies

    def context(self):
        with patch.object(agent_tools, "local_only", wraps=agent_tools.local_only) as scan:
            result = self.store.context(self.codex, "港区测绘", 4)
        call = self.call()
        trace = call["trace"]
        self.assertGreaterEqual(trace["candidates"], 60)
        self.assertEqual(_validated_text(result, automatic=True), result["text"])
        self.assertEqual(trace["context_chars"], len(result["text"]))
        self.assertLessEqual(len(result["text"]), 1600)
        self.assertEqual(trace["estimated_tokens"], automatic.estimated_tokens(result["text"]))
        self.assertLessEqual(trace["estimated_tokens"], 1200)
        self.assertEqual(trace["ranked"], trace["returned"] + trace["filtered"])
        self.assertEqual(scan.call_count, len(result["items"]))
        return result, call

    def test_three_whole_markdown_entries_and_signed_preview(self):
        bodies = self.populate("bullet")
        result, call = self.context()
        self.assertEqual(len(result["items"]), 3)
        for item in result["items"]:
            body = bodies[item["id"]]
            self.assertIn(item["content"], (body, body.split("- 器材记录")[0] + "…"))
            self.assertIn("最终选定南岸。", item["content"])
        preview = context_preview.preview(self.store, self.owner, call["id"])
        self.assertEqual([s["content"] for s in preview["items"]], [s["content"] for s in result["items"]])

    def test_oversize_skips_expensive_checks_and_preserves_late_short_quote(self):
        bodies = self.populate("long")
        late = self.save("港区测绘", "复核浮标。")
        result, call = self.context()
        self.assertEqual(len(result["items"]), 3)
        self.assertEqual(result["items"][-1]["id"], late["id"])
        self.assertGreaterEqual(call["trace"]["over_budget"], 60)
        for item in result["items"][:2]:
            self.assertEqual(item["content"], bodies[item["id"]])

    def test_no_denial_removed_when_many_long_candidates_compete(self):
        bodies = self.populate("denied", matches=527)
        result, call = self.context()
        self.assertEqual(len(result["items"]), 2)
        self.assertLess(call["trace"]["ranked"], 150)
        for item in result["items"]:
            self.assertEqual(item["content"], bodies[item["id"]])
            self.assertIn("不再使用南岸", item["content"])

    def test_bounded_tail_after_three_full_claims(self):
        bodies = self.populate("third", matches=80, count=80)
        result, call = self.context()
        self.assertEqual(len(result["items"]), 3)
        self.assertGreater(call["trace"]["over_budget"], 0)
        self.assertLess(call["trace"]["ranked"], 25)
        for item in result["items"]:
            self.assertEqual(item["content"], bodies[item["id"]])

    def test_omitted_bullet_still_subject_to_full_source_guard(self):
        body = "- 港区测绘沿南岸布点。\n- " + "逐项检查，" * 60 + "fixture@example.invalid"
        forbidden = self.save("港区测绘", body)
        for i in range(5):
            self.save(f"岸线记录{i}", f"港区测绘沿南岸设置第{i}个标点。")
        result = self.store.context(self.codex, "港区测绘", 4)
        self.assertTrue(result["items"])
        self.assertNotIn(forbidden["id"], result["text"])
        self.assertGreater(self.call()["trace"]["restricted"], 0)

    def test_long_probe_matches_full_tokenization(self):
        import ranking

        for query in ("岸线", "北 AB23 3_4", "南岸归档", "甲乙 B 甲 ＫＭ 里", "ＫＭ 版本 a_b-12"):
            wanted = ranking.terms(query)
            probe = ranking._long_probe(wanted)
            for title, body in (
                ("南岸", "归档后继续核对。"),
                ("岸线北", "北岛 ab234 33_4 B7 分区甲乙"),
                ("北", "ＡＢ23，3_4，甲，乙，ＫＭ。"),
                ("甲乙", "北岸线" * 990 + "甲 B 里 ＫＭ a_b-12"),
            ):
                h, c, t, all_terms = ranking.lexical_features(title, body)
                self.assertEqual(probe(title, body), (h, c, wanted & t, wanted & all_terms))

    def test_long_store_ranking_scores_match_unoptimized_features(self):
        import ranking

        for i in range(6):
            self.save(f"港区测绘 {i}", "测量岸线。" * 520 + f"甲 AB{i}。")
        for query in ("港区测绘", "甲 AB2", "岸线"):
            expected = self.store.search(self.hermes, query, 5)
            with patch.object(self.store.features, "long_probe", None):
                self.assertEqual(self.store.search(self.hermes, query, 5), expected)
