"""A synthetic one-owner snapshot, with no store, host or model."""
from unittest import TestCase

from curator_dossiers import project_profiles
from test_curator_graph_v24 import card


class ProjectProfiles(TestCase):
    def test_linked_evidence_is_branch_local(self):
        rows = [
            card(1, "工程说明", "内部代号松果。目标是减少重复。采用双层架构。", explicit=True, topic="青枫"),
            card(2, "变更", "我决定采用分区缓存。", kind="decision"),
            card(3, "检查", "测试通过，尚未上线。"),
            card(4, "检查副本", "测试通过，尚未上线。"),
            card(5, "交接", "阻塞项：接口超时。下一步排查链路。"),
            card(6, "发布", "已正式上线。", branch="dev", record=dict(
                topic="青枫", branch="dev", stage="released", certainty="confirmed", evidence="生产环境上线回执")),
            card(7, "仅候选", "验收已通过。"),
            card(8, "标题", metadata=True),
            card(9, "已排除", "已实现导出。", excluded=True),
        ]
        cards = {c["id"]: c for c in rows}
        plans = {k: dict(project=dict(name="青枫", state="candidate" if k == "7" else "linked",
                                     supports=[], auto=k == "5")) for k in cards}
        base, dev = project_profiles(cards, plans)
        self.assertEqual((base["branch"], base["count"], base["aliases"], base["automatic"]), ("", 4, ["松果"], True))
        fields = {f["label"]: f["refs"] for f in base["fields"]}
        self.assertEqual(fields["测试通过"], [dict(id="4", revision=1)])
        self.assertTrue({"目标与范围", "架构与环境", "决策与原因", "遗留问题", "待办", "交接"} <= fields.keys())
        self.assertFalse(any("上线" in k or "验收" in k for k in fields))
        self.assertEqual([r["id"] for r in base["timeline"]], ["1", "2", "4", "5"])
        self.assertEqual(dev["branch"], "dev")
        self.assertIn("上线已确认", [f["label"] for f in dev["fields"]])
        self.assertNotIn("接口超时", str(base))
        self.assertNotIn("生产环境上线回执", str(dev))
