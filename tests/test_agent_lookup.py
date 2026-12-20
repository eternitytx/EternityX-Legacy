"""Synthetic, local-only coverage of the curator's reference selection."""

import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import agent_tools as tools
from memory import Store


class Encoder:
    key = "synthetic"
    dims = 2

    def encode(self, text):
        # Intentionally collide unrelated texts. Only the red fixture is orthogonal.
        return np.array([0, 1] if "红色" in text else [1, 0], dtype="<f4")


def record(evidence="回执", topic="青枫", branch="work", stage="tested"):
    return dict(topic=topic, branch=branch, stage=stage, evidence=evidence)


class LookupTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(root, Encoder())
        self.actor = self.store.auth(self.store.issue("a", "space", "Studio", "studio", True))
        self.identity = ("space", "a")

    def save(self, title, body, actor=None, **options):
        return self.store.save(actor or self.actor, dict(title=title, body=body, **options))

    def check(self, note, proposals=()):
        with self.store.db() as db:
            notes = tools.load(db, self.identity, [tools.ref(note)])
        return tools.check(self.store, self.identity, notes, proposals, lambda: True)

    def expect(self, note, target, rule="related", op="inspect"):
        result = self.check(note)
        self.assertEqual(result["findings"], [
            dict(rule=rule, op=op, source=1, target=tools.ref(target))
        ])
        return result

    def test_exact_precedence_literal_kind_and_archive_boundary(self):
        old = self.save("早期方案", "启用 A 模式")
        self.save("另一个版本", "启用 Ａ  模式")
        self.save("不同类型", "启用 A 模式", kind="decision")
        conflict = self.save("启动策略", "禁用 A 模式")
        draft = self.save("启动策略", "启用 A 模式", status="draft")
        other = self.save("启动策略", "暂缓启用", status="draft")
        normalized = self.save("同意方案", "启用   A 模式", status="draft")
        with patch("memory.stamp", return_value="9999-01-01"):
            active = self.save("已有方案", "启用 A 模式")
        with patch.object(self.store.encoder, "encode", side_effect=AssertionError):
            self.expect(active, old, "duplicate")
            self.expect(draft, active, "duplicate", "archive")
            self.expect(other, conflict, "conflict")
            self.assertEqual(self.check(normalized)["findings"][0]["op"], "inspect")

    def test_identical_vectors_do_not_link_dates_generic_titles_or_codes(self):
        self.save("2026年12月16日", "今天完成导出账单，测试通过")
        self.save("系统检查", "2026-12-16 排班已通过，build-102")
        self.save("Shipping", "on an old map")
        for title, body in [
            ("2026年12月16日", "今天完成整理相册，测试通过"),
            ("日报", "2026-12-16 排班更新，build-103"),
            ("客户回访", "2026-12-16 测试通过"),
            ("Archive", "on an art tour"),
            ("daily notes", "today project status update 2026-12-16"),
        ]:
            with self.subTest(body=body):
                self.assertEqual(self.check(self.save(title, body, status="draft"))["findings"], [])

    def test_vector_breaks_lexical_tie_and_no_encoder_falls_back(self):
        with patch("memory.stamp", side_effect=["2026-01-01", "2026-01-02", "2026-01-03"]):
            blue = self.save("蓝色", "排班冲突")
            red = self.save("红色", "排班冲突")
            query = self.save("复核", "排班冲突复现", status="draft")
        self.assertEqual(self.expect(query, blue)["searches"], 1)
        self.store.encoder = None
        self.assertEqual(self.expect(query, red)["searches"], 0)
        self.save("红色", "排班冲突", id=red["id"], revision=1, status="archived")
        self.expect(query, blue)

    def test_evidence_scope_and_revision_without_encoder(self):
        good = self.save("测试摘要", "等待确认", record=record("run-42"))
        query = self.save("部署清单", "等待下一步", record=record("ＲＵＮ-42", stage="decided"),
                          status="draft")
        self.save("误匹配", "无关", record=record("run-420"))
        self.save("部署清单", "等待下一步", record=record("run-42", branch="Work"))
        self.save("部署清单", "等待下一步", record=record("run-42", branch=""))
        self.save("部署清单", "等待下一步", record=record("run-42", topic="青枫二"))
        self.save("部署清单", "等待下一步")
        self.save("候选", "同项目", record=record("run-42"), status="draft")
        for user, space in (("b", "space"), ("a", "elsewhere")):
            actor = self.store.auth(self.store.issue(user, space, "Studio", "studio", True))
            self.save("部署清单", "等待下一步", actor, record=record("run-42", stage="decided"))
        self.store.encoder = None
        self.expect(query, good)
        self.store.encoder = Encoder()
        self.save("迁移后", "等待确认", id=good["id"], revision=1, record=record("run-42", branch="x"))
        self.assertEqual(self.check(query)["findings"], [])

    def test_dossier_duplicate_is_only_inspect_and_stage_is_independent(self):
        old = self.save("原文", "完全相同", record=record())
        draft = self.save("重述", "完全相同", status="draft", record=record())
        self.expect(draft, old, "duplicate")
        changed = self.save("重述", "完全相同", status="draft", record=record(stage="released"))
        self.assertNotIn("duplicate", [f["rule"] for f in self.check(changed)["findings"]])

    def test_sensitive_fields_and_unauthorized_neighbors(self):
        self.save("合成用户@example.invalid", "升级回滚")
        self.save("共享", "升级回滚", scope="shared")
        self.save("归档", "升级回滚", status="archived")
        query = self.save("候选", "升级回滚", status="draft")
        self.assertFalse(self.check(query)["findings"])
        self.save("参考", "升级回滚", record=record("https://example.invalid"))
        project = self.save("回滚计划", "升级回滚", record=record(), status="draft")
        self.assertFalse(self.check(project)["findings"])
        self.save("允许", "升级回滚")
        personal = self.save("联系 a@example.invalid", "升级回滚", status="draft")
        with patch.object(self.store.encoder, "encode", side_effect=AssertionError):
            self.assertFalse(self.check(personal)["findings"])

    def test_proposal_duplicate_and_unindexed_fallback(self):
        old = self.save("资料", "仅使用本地模型")
        query = self.save("整理", "决定：仅使用本地模型。其他说明。", status="draft")
        proposal = dict(body="仅使用本地模型", evidence=[dict(source=1)])
        self.assertEqual(self.check(query, [proposal])["skipped"], 1)
        with self.store.db(True) as db:
            db.execute("DELETE FROM keywords")
        self.store.encoder = None
        self.expect(query, old)

    def test_vector_shortlist_is_bounded_and_excludes_sensitive_matches(self):
        valid = set()
        for i in range(45):
            valid.add(self.save(f"样本{i}", f"档案导出方案{i}")["id"])
        self.save("档案导出", "档案导出 https://example.invalid")
        query = self.save("复核", "档案导出是否可用", status="draft")
        with patch.object(self.store.vectors, "batches", wraps=self.store.vectors.batches) as batches:
            result = self.check(query)
        self.assertIn(result["findings"][0]["target"][0], valid)
        self.assertEqual(batches.call_count, 1)
        keys = self.store.vectors.snapshot[0][2]
        self.assertEqual(len(keys), 32)
        self.assertTrue(all(uid in valid for uid, _, _ in keys))
