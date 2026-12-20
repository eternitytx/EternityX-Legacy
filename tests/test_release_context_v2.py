"""Local retrieval and actual client formatting, without transport or model services."""

from types import SimpleNamespace
from unittest.mock import patch

from adapters.recall.client import Recall
from test_retrieval_v2 import RetrievalFixture
import automatic


def refs(payload):
    return [(item["id"], item["revision"]) for item in payload["items"]]


class ReleaseContext(RetrievalFixture):
    def test_cross_client_status_and_bounded_handoff(self):
        decision = self.milestone("选址", "已决定先在甲机试运行。", "decided", kind="decision")
        tested = self.milestone("构建检查", "测试通过。", "tested")
        self.milestone("异项目", "已正式发布。", "released", topic="远山")
        self.milestone("另一分支", "生产已上线。", "released", branch="other")
        self.milestone("下一步", "计划部署到正式环境。", "proposed")
        expected = [(tested["id"], 1), (decision["id"], 1)]
        self.assertEqual(refs(self.store.context(self.codex, "继续潮汐")), expected[::-1])

        def request(endpoint, body, **options):
            self.assertEqual(endpoint, "context")
            return self.store.context(self.hermes, **body)

        client = SimpleNamespace(learning=False, request=request)
        for query in ("上线了吗", "那现在已经上线了吗？", "is it live?", "部署了吗"):
            with self.subTest(query=query):
                text, count = Recall.automatic_context(client, query)
                self.assertEqual(count, 2)
                self.assertTrue(text.startswith(automatic.NOTICE + "尚无上线证据。\n"))
                self.assertIn("测试通过", text)
                self.assertNotIn("已正式发布", text)
                self.assertLessEqual(len(text), 1600)
                self.assertLessEqual(automatic.estimated_tokens(text), 1200)
                self.assertEqual(self.call()["trace"]["context_chars"], len(text))
        result = self.hand(focus="上线了吗？", budget=512)
        self.assertEqual(refs(result), expected)
        self.assertEqual([s["stage"] for s in result["items"]], ["tested", "decided"])
        self.assertEqual(result["release"], "unknown")
        self.assertLessEqual(len(result["text"]), 512)
        self.assertEqual(refs(self.hand(focus="发布了吗", limit=1)), expected[:1])
        self.assertFalse(self.store.context(self.codex, "陌生项目上线了吗")["items"])
        self.assertFalse(self.store.context(self.hermes, "上线了吗")["items"])

    def test_deployment_intent_and_archived_release_have_no_positive_credit(self):
        tested = self.milestone("检查", "回归通过。", "tested")
        self.milestone("发布测试", "发布测试通过。", "released")
        plan = self.milestone("安排", "计划在周五部署到生产环境。", "released")
        for result in (self.hand(), self.hand(focus="上线了吗")):
            self.assertEqual(result["release"], "unknown")
            self.assertEqual(refs(result), [(tested["id"], 1)])
        result = self.store.context(self.hermes, "潮汐上线了吗")
        self.assertIn("尚无上线证据", result["text"])
        self.assertNotIn(plan["id"], result["text"])
        live = self.milestone("生产回执", "已正式上线。", "released")
        confirmed = self.store.context(self.codex, "上线了吗", limit=1)
        self.assertEqual(refs(confirmed), [(live["id"], 1)])
        self.assertIn("本人确认已上线", confirmed["text"])
        self.save("生产回执", "撤回。", id=live["id"], revision=1, status="archived")
        self.assertFalse(self.store.context(self.hermes, "上线了吗")["items"])
        self.assertEqual(self.hand()["release"], "unknown")
        self.assertEqual(refs(self.store.context(self.hermes, "潮汐上线了吗")), [(tested["id"], 1)])

    def test_unbranched_anchor_does_not_switch_to_branch_or_back(self):
        common = self.milestone("试运行", "已决定先在甲机试运行。", "decided")
        self.milestone("生产", "已正式上线。", "released")
        test = self.milestone("测试", "测试通过。", "tested", branch="dev")
        limited = self.store.context(self.codex, "继续潮汐", limit=1, branch="dev")
        self.assertEqual(refs(limited), [(common["id"], 1)])
        self.assertFalse(self.store.context(self.hermes, "上线了吗")["items"])
        self.store.context(self.codex, "继续潮汐")
        self.assertFalse(self.store.context(self.hermes, "上线了吗", branch="dev")["items"])
        self.store.context(self.codex, "继续潮汐", branch="dev")
        status = self.store.context(self.hermes, "上线了吗")
        self.assertEqual(refs(status), [(test["id"], 1)])
        self.assertIn("尚无上线证据", status["text"])

    def test_filtered_release_cannot_annotate_test(self):
        self.milestone("生产", "已正式发布。", "released")
        test = self.milestone("检查", "QX-88 测试通过。", "tested")
        status = self.store.context(self.hermes, "潮汐 QX-88 上线了吗")
        self.assertEqual(refs(status), [(test["id"], 1)])
        self.assertIn("尚无上线证据", status["text"])

    def test_source_revocation_excludes_derived_reads_only(self):
        import context_preview
        import evolution

        release = self.milestone("生产回执", "生产发布成功。", "released")
        test = self.milestone("检查", "测试通过。", "tested")
        self.assertIn("本人确认已上线", self.store.context(self.hermes, "潮汐上线了吗")["text"])
        call = self.call()
        with patch.object(evolution, "projection_exclusions", create=True,
                          return_value={release["id"]}) as policy:
            self.assertFalse(self.store.context(self.codex, "上线了吗")["items"])
            prior = context_preview.preview(self.store, self.owner, call["id"])
            self.assertNotIn(release["id"], str(prior["items"]))
            status = self.store.context(self.codex, "潮汐上线了吗")
            self.assertEqual(refs(status), [(test["id"], 1)])
            self.assertIn("尚无上线证据", status["text"])
            result = self.hand()
            self.assertEqual(refs(result), [(test["id"], 1)])
            self.assertEqual(result["release"], "unknown")
            self.assertEqual(policy.call_args.args[1], ("lab", "a"))
            self.assertIn(release["id"], [n["id"] for n in self.store.search(self.codex, "生产回执")])

    def test_stage_table_cannot_restore_an_excluded_projection_item(self):
        import project_discovery

        self.milestone("正式回执", "生产已上线。", "released")
        test = self.milestone("检查", "测试通过。", "tested")
        original = project_discovery.evidence

        def filtered(*args, **kwargs):
            data = original(*args, **kwargs)
            data["items"] = [r for r in data["items"] if r["stage"] != "released"]
            return data

        with patch.object(project_discovery, "evidence", side_effect=filtered):
            result = self.hand()
            self.assertEqual(result["release"], "unknown")
            self.assertEqual(refs(result), [(test["id"], 1)])
            self.assertEqual(refs(self.store.context(self.codex, "潮汐上线了吗")), [(test["id"], 1)])

    def test_topic_substring_is_not_a_release_reference(self):
        release = self.milestone("正式回执", "已正式上线。", "released")
        self.assertFalse(self.store.context(self.hermes, "新潮汐项目上线了吗")["items"])
        self.assertFalse(self.store.context(self.hermes, "潮汐二期上线了吗")["items"])
        self.assertEqual(refs(self.store.context(self.codex, "请问潮汐项目上线了吗")), [(release["id"], 1)])

    def test_intent_only_and_explicit_conditions_use_different_unknown_labels(self):
        for i, (body, warning) in enumerate((
            ("计划上线。", False), ("预计明天部署。", False), ("测试环境已发布。", False),
            ("生产发布已撤回。", True), ("计划部署，但尚未上线。", True),
            ("如果审批通过后才上线。", True), ("planned deployment", False),
        )):
            branch = f"scope{i}"
            with self.subTest(body=body):
                tested = self.milestone("检查", "测试通过。", "tested", branch=branch)
                self.milestone("状态", body, "released", branch=branch)
                expected = "上线记录含否定或条件，需核对" if warning else "尚无上线证据"
                hand = self.hand(branch=branch, focus="上线了吗")
                self.assertEqual((hand["release"], hand["release_note"]), ("unknown", expected))
                self.assertEqual(refs(hand), [(tested["id"], 1)])
                self.store.context(self.codex, "继续潮汐", branch=branch)
                answer = self.store.context(self.hermes, "上线了吗")
                self.assertEqual(refs(answer), [(tested["id"], 1)])
                self.assertIn(expected, answer["text"])

    def test_revoked_writer_cannot_supply_warning_or_followup_anchor(self):
        writer = self.actor("Writer", access="write")
        tested = self.milestone("检查", "测试通过。", "tested")
        prior = self.save("发布", "生产发布成功。", actor=writer, kind="event",
                          record=dict(topic="潮汐", stage="released", evidence="生产发布回执"))
        self.assertEqual(refs(self.store.context(self.codex, "潮汐上线了吗", 1)), [(prior["id"], 1)])
        self.assertEqual(self.hand()["release"], "reported")
        self.save("回滚", "生产发布已撤回。", actor=writer, kind="event",
                  record=dict(topic="潮汐", branch="beta", stage="released", evidence="生产发布已撤回。"))
        self.assertEqual(self.hand(branch="beta")["release_note"], "上线记录含否定或条件，需核对")
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (writer["id"],))
        self.assertFalse(self.store.context(self.hermes, "上线了吗")["items"])
        self.assertEqual(self.hand(branch="beta")["release_note"], "尚无上线证据")
        for result in (self.hand(), self.store.context(self.hermes, "潮汐上线了吗")):
            self.assertEqual(refs(result), [(tested["id"], 1)])
            self.assertIn("尚无上线证据", result["text"])
