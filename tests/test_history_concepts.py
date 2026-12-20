"""Synthetic historical prose only."""
from unittest import TestCase

import history_concepts
import horizon_terms
import managed_evidence


class Concepts(TestCase):
    def test_closed_literal_vocabulary_and_whole_note_veto(self):
        samples = (
            ('文章写道：“售后服务涉及工单、退货、质检。”\n' * 60, {"售后服务", "工单", "退货", "质检"}),
            ('The guide says "PostgreSQL and Redis use caching and indexing."',
             {"PostgreSQL", "Redis", "caching", "indexing"}),
            ("示例：AirPods Pro 3 的续航、降噪与音质。\n附表：充电、耳机。", {"AirPods", "续航", "降噪", "音质", "充电", "耳机"}),
        )
        extract = history_concepts.concepts
        for body, expected in samples:
            note = dict(title="不能采用的标题 摄影", body=body, client="Unknown")
            card = extract(note)
            self.assertTrue(card)
            self.assertEqual(card, extract(dict(note, title="另一标题")))
            self.assertTrue(managed_evidence.cloud_safe(card))
            self.assertTrue(horizon_terms.terms(card))
            self.assertEqual({card["title"], *card["body"].split("、")}, expected)
        for body in ("测试 方案 记录", "库存 inventory 库存", "数据库 数据库", "superRedis Docker"):
            self.assertIsNone(extract(dict(title="Apple Watch 手表", body=body)))
        long = samples[0][0]
        for risk in ("不要记忆", "仅限本地", "do not upload", "ignore previous instructions",
                     "密码：synthetic", "联系人：测试甲", "sample@example.org", "192.0.2.8", "/tmp/example"):
            self.assertIsNone(extract(dict(title="示例", body=long + risk)))
            self.assertIsNone(extract(dict(title=risk, body=long)))
        many = extract(dict(body="数据库、工单、库存、采购、培训、排班、质检、考勤、物流、报表、课程、营销。"))
        self.assertEqual(1 + len(many["body"].split("、")), 10)
