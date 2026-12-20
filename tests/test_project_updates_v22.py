"""Synthetic current-revision updates, without a per-reader tracking write."""
from test_project_discovery import DiscoveryFixture
import project_discovery


class Updates(DiscoveryFixture):
    def put_record(self, title, text, prior=None, branch="main", stage="unknown", **extra):
        fields = dict(id=prior["id"], revision=prior["revision"]) if prior else {}
        return self.put(title, body=text, record=dict(topic="青枫", branch=branch, stage=stage,
                        evidence="合成记录"), **fields, **extra)

    def updates(self, actor=None):
        with self.s.db() as db:
            return project_discovery.handover(db, actor or self.reader, None, "青枫", branch="main")["updates"]

    def test_adjacent_changes_closures_and_exclusions(self):
        old = self.put_record("入口", "旧版不应输出")
        note = self.put_record("入口", "新的入口说明", old)
        start = self.put_record("构建", "完成开发", stage="implemented")
        test = self.put_record("构建", "回归通过。", start, stage="tested")
        done = self.put_record("权限", "已解决权限阻塞。下一步计划上线。")
        moved = self.put_record("旁支", "其他分支原文", branch="Main")
        self.put_record("旁支", "迁入说明", moved)
        self.put_record("日常", "背景资料。")
        self.put_record("设想", "如果回归通过，已完成后再发布。")
        items = self.updates()
        self.assertEqual({i["id"]: i["kind"] for i in items},
                         {note["id"]: "revised", test["id"]: "changed", done["id"]: "closed"})
        self.assertNotIn("旧版", str(items))
        self.assertNotIn("上线", str(items))
        self.assertIn("已测试", str(items))
        self.assertFalse(self.updates(self.other))
        self.put_record("权限", "已解决权限阻塞。", done, status="archived")
        self.assertNotIn(done["id"], str(self.updates()))

    def test_bound_and_shape(self):
        for i in range(10):
            self.put_record(f"模块{i}", f"已完成模块{i}验收。")
        rows = self.updates()
        self.assertEqual(len(rows), 8)
        self.assertTrue(all(set(x) == {"id", "revision", "kind", "text"} and x["revision"] == 1 for x in rows))
