"""Only synthetic, in-memory cards."""
from unittest import TestCase

from curator_filing import routes
from test_curator_graph_v24 import card


class Filing(TestCase):
    def test_private_cross_filing_and_independent_support(self):
        rows = [
            card(1, "青枫项目的数据库备份", "索引故障，恢复后复测。", topic="青枫",
                 kind="experience", bucket="project"),
            card(2, "星轨校准方法", "光学误差已修正。"),
            card(3, "星轨校准流程", "镜面角度已确认。"),
            card(4, "星轨校准清单", "不同分支。", branch="other"),
            card(5, "耳机音质", "服务器部署", metadata=True, kind="entity", bucket="entity"),
            card(6, "今日工作记录", "更新完成。"),
            card(7, "联系人张三的邮箱", "密钥不可归档。"),
        ]
        cards = {n["id"]: n for n in rows}
        plans = {i: dict(metadata=n["metadata"], themes=[]) for i, n in cards.items()}
        plans["1"]["project"] = plans["5"]["project"] = dict(name="青枫", state="linked", supports=[])
        plans["5"]["themes"] = ["服务器"]
        paths = routes(cards, plans)
        self.assertIn(["项目", "青枫", "数据库", "备份"], paths["1"])
        self.assertEqual({p[0] for p in paths["1"]}, {"项目", "专题", "经验"})
        self.assertEqual(paths["2"][0][1], paths["3"][0][1])
        self.assertFalse(paths["4"] or paths["6"] or paths["7"])
        self.assertIn(["实体", "耳机"], paths["5"])
        self.assertNotIn("服务器", str(paths["5"]))
        self.assertNotIn("项目", str(paths["5"]))
        self.assertNotIn("星轨", str(paths))
        self.assertEqual(paths["2"][0][1], "校准")
        self.assertTrue(all(len(v) <= 5 and all(len(s) <= 60 for p in v for s in p)
                            for v in paths.values()))
        for change in (dict(locked=True), dict(body=rows[1]["body"]), dict(excluded=True)):
            self.assertFalse(routes({**cards, "3": dict(rows[2], **change)}, plans)["2"])
