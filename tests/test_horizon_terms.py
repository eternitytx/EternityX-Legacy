"""Synthetic literal extraction. No database, model, or host."""
from unittest import TestCase

from horizon_terms import shared, terms
from test_curator_discovery_v25 import row


class HorizonTerms(TestCase):
    def test_open_compounds_and_literal_support(self):
        for topic in ("声场校准", "星轨摄影", "晶圆检测", "软体驱动", "织物力学"):
            a = row("a", topic + "参数", "整理" + topic + "的实验记录。", 1)
            b = row("b", "低温" + topic, "重新测量" + topic + "误差。", 2)
            self.assertIn(topic, terms(a))
            self.assertIn(topic, shared([a, b]))
            self.assertTrue(all(t in a["title"] + a["body"] and t in b["title"] + b["body"]
                                for t in shared([a, b])))
        c = row("c", "陶瓷烧结、纤维编织、星云观测、薄膜沉积、软体驱动", "声场校准、光谱成像、地层测绘、声波散射。", 3)
        self.assertEqual(len(terms(c)), 8)
        self.assertNotIn("耳机", terms(row("d", "AirPods Pro 3", "对比产品规格。", 4)))

    def test_title_only_privacy_and_independence(self):
        a = row("a", "薄膜沉积", "体积测量流程", 1, metadata=True)
        b = row("b", "体积测量", "低温薄膜沉积", 2)
        self.assertEqual(terms(a), ["薄膜沉积"])
        self.assertEqual(shared([a, b]), ["薄膜沉积"])
        self.assertFalse(shared([a, a]))
        self.assertFalse(shared([dict(a, event=dict(a["event"], batch="same")),
                                 dict(b, event=dict(b["event"], batch="same"))]))
        self.assertFalse(shared([a, dict(b, branch="other")]))
        self.assertFalse(shared([b, row("c", "转录", b["body"], 3)]))
        for text in ("张三负责薄膜沉积", "设备编号 ZX-1024", "/tmp/private/project", "token=synthetic123",
                     "需要继续完成", "请帮我整理记录", "不要记忆。薄膜沉积"):
            self.assertFalse(terms(row("x", text, "", 1)), text)
