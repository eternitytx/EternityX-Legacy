"""Offline alternating entry points, with a deterministic colliding encoder."""

from unittest.mock import patch

import agent_ask
import agent_tools
import automatic
import context_preview
import file_guard
import memory
import ranking
from test_retrieval_v2 import RetrievalFixture


class RotationTests(RetrievalFixture):
    def populate(self, count=12):
        with self.store.db(True) as db:
            for i in range(count):
                self.store.save(self.owner, dict(
                    title=f"展馆导览{i}号", body=f"展馆导览{i}号灯光布置建议。" +
                    "空场拍摄采用侧光照明。" * 32 + "入口动线向右。"), transaction=db)

    def test_rotation_reuses_only_unchanged_verified_view(self):
        self.populate()
        q = "展馆导览"
        reader = self.codex
        ask = agent_ask.Request(query=q)
        with patch.object(file_guard, "configured", return_value=(b"S" * 32, {})), \
                patch.object(agent_tools, "record_for", wraps=agent_tools.record_for) as metadata:
            original = self.store.context(reader, q, 5)
            self.assertEqual(metadata.call_count, 0)
            self.assertEqual(len(original["items"]), 5)
            self.assertLessEqual(len(original["text"]), 1600)
            self.assertLessEqual(automatic.estimated_tokens(original["text"]), 1200)
            view = self.store.vectors.snapshot
            self.assertIsNotNone(view)
            self.assertTrue(self.store.checked_context)
            with patch.object(ranking, "lexical_features", wraps=ranking.lexical_features) as features:
                for i in range(3):
                    for j in range(3):
                        route = (i + j) % 3
                        if route == 0:
                            self.store.search(reader, q, 5)
                        elif route == 1:
                            agent_ask.collect(self.store, reader, ask)
                        else:
                            with patch.object(memory, "known", wraps=memory.known) as known:
                                self.assertEqual(self.store.context(reader, q, 5), original)
                                self.assertFalse(any(len(c.args[0]) > 100 for c in known.call_args_list))
                        self.assertIs(self.store.vectors.snapshot, view)
                self.assertEqual(features.call_count, 0)
            # Same owner and candidate revisions, different credential.
            agent_ask.collect(self.store, self.hermes, ask)
            self.assertIsNot(view, self.store.vectors.snapshot)
            self.assertFalse(self.store.checked_context)
            self.store.context(reader, q, 5)
            view = self.store.vectors.snapshot
            head = original["items"][0]
            self.save(head["title"], "展馆导览新版。", id=head["id"], revision=1)
            agent_ask.collect(self.store, reader, ask)
            self.assertIsNot(view, self.store.vectors.snapshot)
            self.assertFalse(self.store.checked_context)

    def test_budget_retains_original_slices_and_stops_when_full(self):
        self.populate(60)
        result = self.store.context(self.hermes, "展馆导览", 10)
        call = self.call()
        self.assertLess(call["trace"]["ranked"], 10)
        self.assertEqual(call["trace"]["estimated_tokens"], automatic.estimated_tokens(result["text"]))
        preview = context_preview.preview(self.store, self.owner, call["id"])
        self.assertEqual([s["content"] for s in preview["items"]], [s["content"] for s in result["items"]])
        self.assertTrue(all(s["content"].endswith("。…") for s in result["items"]))

    def test_procedure_and_status_are_distinct(self):
        guide = self.save("展馆导览发布前检查", "展馆导览发布前要核对入口动线。")
        self.assertEqual(self.store.context(self.hermes, "展馆导览发布前要注意什么？")["items"][0]["id"],
                         guide["id"])
        self.assertFalse(self.store.context(self.hermes, "展馆导览已发布了吗？")["items"])
        self.milestone("展馆导览决定", "先试用。", "decided", topic="展馆导览")
        data = self.store.context(self.hermes, "展馆导览发布前要注意什么？")
        self.assertEqual(data["items"][0]["id"], guide["id"])
        self.assertNotIn("上线证据", data["text"])
        scoped = self.store.context(self.hermes, "展馆导览发布前要注意什么？", branch="dev")
        self.assertEqual([r["id"] for r in scoped["items"]], [guide["id"]])
        self.assertFalse(self.store.context(self.hermes, "陌生项目上线时间是多少？")["items"])
        self.assertIn("尚无上线证据", self.store.context(self.hermes, "展馆导览已发布了吗？")["text"])

    def test_cannot_trim_restrictions_or_credentials_away(self):
        body = "会场导览使用北门。" + "请核对备用通道。" * 30 + "更正，不要使用北门。"
        self.save("会场导览", body)
        self.save("会场导览隐私", body + "请联系 fixture@example.invalid。")
        result = self.store.context(self.hermes, "会场导览", 5)
        self.assertEqual([s["content"] for s in result["items"]], [body])

    def test_release_times_and_acceptance_are_not_instructions(self):
        guide = self.save("展馆发布流程", "展馆发布流程在周一复核，展馆上线后注意入口。")
        for q in ("展馆上线时间是什么？", "展馆上线时间是何时？", "展馆发布日期", "展馆上线后有验收吗？"):
            with self.subTest(query=q):
                self.assertFalse(self.store.context(self.codex, q)["items"])
        for q in ("展馆发布流程", "展馆上线后注意什么？"):
            self.assertEqual(self.store.context(self.codex, q)["items"][0]["id"], guide["id"])
        release = self.milestone("正式回执", "周二生产已上线。", "released", topic="展馆")
        accepted = self.milestone("检查完成", "本人已验收。", "accepted", topic="展馆")
        self.milestone("检查", "已通过测试。", "tested", topic="展馆")
        self.store.context(self.codex, "继续展馆")
        result = self.store.context(self.hermes, "上线后有验收吗？", 2)
        self.assertEqual([i["id"] for i in result["items"]], [release["id"], accepted["id"]])
        self.assertIn("本人确认已上线", result["text"])

    def test_noncompeting_values_do_not_trigger_full_privacy_scans(self):
        for i in range(25):
            self.save(f"试验台{i}", f"试验台{i}的负责人为北风。")
        with patch.object(automatic, "may_inject", wraps=automatic.may_inject) as guard:
            result = self.store.context(self.hermes, "试验台", 1)
            self.assertEqual(len(result["items"]), 1)
            self.assertLess(guard.call_count, 5)

    def test_no_truncation_for_single_candidate_and_marker_generation_changes(self):
        body = "展馆导览注意入口。" + "镜头朝向南区。" * 35
        self.save("展馆导览", body)
        with patch.object(file_guard, "configured", return_value=(b"A" * 32, {})):
            self.assertEqual(self.store.context(self.codex, "展馆导览", 5)["items"][0]["content"], body)
        with patch.object(file_guard, "configured", return_value=(b"B" * 32, {})), \
                patch.object(agent_tools, "local_only", return_value=True) as guard:
            self.assertFalse(self.store.context(self.codex, "展馆导览", 5)["items"])
            guard.assert_called()
