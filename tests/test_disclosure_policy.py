"""The permission to share short procedures does not override a narrower audience."""

from types import SimpleNamespace
import tempfile
import unittest

import agent_ask
import agent_tools
from memory import Store
from test_agent_lookup import Encoder

PROCEDURE = "升级前先备份，再验证。"
RESTRICTED = (
    "仅本地", "仅供本人参考", "只供本人使用", "只在本机", "不得外发", "请勿自动共享",
    "不要转发", "不允许上传", "不要对外分享", "禁止公开", "切勿上云", "仅内部",
    "LOCAL ONLY", "Do not forward", "ｄｏ ｎｏｔ ｓｈａｒｅ", "归属：待确认", "身份尚未核实",
)


class DisclosurePolicy(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(root, Encoder())
        self.writer = self.store.auth(self.store.issue("a", "lab", "Writer", "write", True, True))
        self.reader = self.store.auth(self.store.issue("b", "lab", "Reader", "read", True))

    def procedure(self, marker, *, title=False):
        return dict(
            title="团队经验" + (marker if title else ""),
            body=PROCEDURE + ("" if title else marker),
            kind="experience", scope="auto",
        )

    def test_automatic_grant_does_not_override_an_explicit_restriction(self):
        for n, marker in enumerate((*RESTRICTED, "待确认", "未核实")):
            with self.subTest(marker=marker):
                data = self.procedure(marker, title=n % 2 == 0)
                # Keep distinct titles so a conflict cannot incidentally protect the record.
                data["title"] += f"样本{n}"
                preview = self.store.classify(self.writer, data)
                self.assertEqual((preview["scope"], preview["rule"]), ("private", "restricted"))
                row = self.store.save(self.writer, data)
                self.assertEqual(row["scope"], "private")
                with self.assertRaises(LookupError):
                    self.store.read(self.reader, row["id"])
        self.assertFalse(self.store.search(self.reader, "升级"))
        allowed = self.store.save(self.writer, self.procedure("已确认"))
        self.assertEqual(allowed["scope"], "shared")
        self.assertEqual(self.store.read(self.reader, allowed["id"])["body"], allowed["body"])

    def test_review_status_does_not_remove_the_local_record(self):
        row = self.store.save(self.writer, self.procedure("待确认"))
        self.assertEqual(row["scope"], "private")
        self.assertEqual(self.store.read(self.writer, row["id"])["body"], row["body"])
        for depth in ("fast", "smart", "deep", "explore"):
            with self.subTest(depth=depth):
                result = agent_ask.collect(
                    self.store, self.writer, agent_ask.Request(query="升级前先备份", depth=depth)
                )
                self.assertEqual([s["id"] for s in result["sources"]], [row["id"]])

    def test_model_preview_checks_audience_in_title_body_and_untransmitted_evidence(self):
        model = SimpleNamespace(
            model=agent_tools.FLASH, url="https://example.invalid", key_path="test", describe=lambda: {}
        )
        for marker in RESTRICTED:
            with self.subTest(marker=marker):
                self.assertTrue(agent_tools.local_only(marker))
                for field in ("title", "body", "evidence"):
                    n = dict(id="1" * 32, revision=1, title="服务", body=PROCEDURE, record=None)
                    if field == "evidence":
                        n["record"] = dict(topic="实验", branch="", evidence=marker)
                    else:
                        n[field] += marker
                    with self.assertRaisesRegex(ValueError, "本地"):
                        agent_tools.model_input([n], "organize", model)

        sample = dict(
            id="1" * 32, revision=1, title="服务", body=PROCEDURE,
            record=dict(topic="实验", branch="", evidence="测试通过"),
        )
        allowed = agent_tools.model_input([sample], "organize", model)
        self.assertIn(PROCEDURE, allowed["text"])
        self.assertNotIn("测试通过", allowed["text"])

    def test_unconfirmed_claims_do_not_enter_any_automatic_route(self):
        for i, (kind, text) in enumerate((
            ("experience", "乙组专用验收流程。升级前先备份，再验证。"),
            ("decision", "服务部署位置已决定改到甲区。"),
            ("fact", "本人身份是本次演练的负责人。"),
            ("experience", "归属待确认。升级前先备份，再验证。"),
            ("fact", "模型建议周三切换，尚未确认。"),
            ("fact", "已授予临时账号管理员权限。"),
            ("experience", "AI 推荐的通用做法。升级前先备份，再验证。"),
        )):
            with self.subTest(i=i):
                data = dict(kind=kind, title=f"检查样本 {i}", body=text, scope="auto")
                proposed = self.store.classify(self.writer, data)
                self.assertEqual((proposed["scope"], proposed["status"]), ("private", "draft"))
                row = self.store.save(self.writer, data)
                self.assertEqual((row["scope"], row["status"]), ("private", "draft"))
        self.assertFalse(self.store.search(self.writer, "检查样本"))
        self.assertFalse(self.store.search(self.reader, "升级前"))
        self.assertEqual(self.store.context(self.writer, "甲区"), {"items": [], "text": ""})

    def test_model_suggestion_in_dossier_evidence_also_needs_review(self):
        data = dict(kind="event", title="周五归档", body="数据需要归档。",
                    record=dict(topic="例行任务", branch="dev", stage="proposed",
                                evidence="AI 建议先压缩后核验。"))
        self.assertEqual(self.store.classify(self.writer, data)["status"], "draft")
        self.assertEqual(self.store.save(self.writer, data)["status"], "draft")
