"""Current project work over ordinary corroborated notes, without formal milestones."""
from unittest.mock import patch

import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class Activity(DiscoveryFixture):
    def setUp(self):
        super().setUp()
        self.change("enable")

    def add(self, day, body, **fields):
        with patch("memory.stamp", return_value=f"2026-01-{day:02d}T12:00:00.000+00:00"):
            row = self.put(f"青枫项目的联调记录{day}", body=body, **fields)
        discovery.tick(self.s)
        return row

    def panel(self):
        with self.s.db() as db:
            db.execute("BEGIN")
            return discovery.handover(db, self.reader, self.s.encoder, "青枫")

    def test_split_reported_clauses_and_exact_closures(self):
        first = self.add(1, "目标：缩短构建时间。环境：本地仓库。阻塞：缺少证书。待办：补齐回归。")
        self.add(2, "已完成索引，计划部署到乙机。下一步：准备验收。阻塞：缺少权限。")
        panel = self.panel()
        self.assertEqual(panel["goal"][0]["text"], "目标：缩短构建时间。")
        self.assertEqual(panel["environment"][0]["text"], "环境：本地仓库。")
        point, = panel["progress"]
        self.assertEqual((point["text"], point["stage"], point["certainty"]), ("已完成索引", "unknown", "reported"))
        self.assertNotIn("计划部署", point["sources"][0]["evidence"])
        self.assertEqual(len(panel["blockers"]), 2)
        self.add(3, "已解决阻塞：缺少证书。已完成：补齐回归。")
        panel = self.panel()
        self.assertEqual([p["text"] for p in panel["blockers"]], ["阻塞：缺少权限。"])
        self.assertNotIn("补齐回归", str(panel["todos"]))
        self.assertIn("准备验收", str(panel["todos"]))
        self.assertIn(first["id"], str(panel["changes"]))
        self.add(4, "阻塞：缺少证书。")
        self.assertEqual(len(self.panel()["blockers"]), 2)

    def test_unrelated_conditional_and_same_time_never_close(self):
        self.add(1, "阻塞：缺少证书。下一步：检查缓存。")
        self.add(2, "已完成迁移。阻塞已解决。计划解决阻塞：缺少证书。")
        self.add(3, "如果检查缓存已完成，就开始验收。")
        self.assertIn("缺少证书", str(self.panel()["blockers"]))
        self.assertIn("检查缓存", str(self.panel()["todos"]))
        self.assertFalse(any("检查缓存" in x["text"] for x in self.panel()["progress"]))

    def test_conflicting_ordinary_sources_suppress_all_versions_until_correction(self):
        self.add(1, "图形服务部署在甲机。")
        other = self.add(2, "图形服务部署在乙机。")
        self.add(3, "图形服务部署在甲机。")
        self.add(4, "图形服务计划部署到丙机。")
        panel = self.panel()
        self.assertTrue(panel["conflicts"])
        self.assertNotIn("部署在", str(panel["changes"]))
        self.assertIn("计划部署", str(panel["todos"]))
        self.add(5, "图形服务部署在甲机。", id=other["id"], revision=1)
        now = self.panel()
        self.assertFalse(now["conflicts"])
        self.assertNotIn("乙机", str(now))
        self.assertTrue(now["environment"])

    def test_explicit_history_inline_resolution_equal_time_and_withdrawal(self):
        self.add(1, "历史阻塞：缺少权限。阻塞：文件缺失，现已解决。待办：核对路径，已完成。")
        self.add(2, "阻塞：缺少证书。待办：检查缓存。")
        self.add(2, "缺少证书已解决。检查缓存已完成。")
        current = self.panel()
        self.assertEqual([r["text"] for r in current["blockers"]], ["阻塞：缺少证书。"])
        self.assertEqual([r["text"] for r in current["todos"]], ["待办：检查缓存。"])
        final = self.add(3, "已解决阻塞：缺少证书。已完成检查缓存。")
        self.assertFalse(self.panel()["blockers"])
        self.assertFalse(self.panel()["todos"])
        self.change("reject", [final["id"]])
        self.assertTrue(self.panel()["blockers"])
        self.assertTrue(self.panel()["todos"])

    def test_disputed_links_do_not_feed_resume_or_context(self):
        a = self.add(1, "图形服务端口为8080。")
        b = self.add(2, "图形服务端口为9090。")
        with self.s.db() as db:
            self.assertFalse(list(discovery.context(db, self.reader, self.s.encoder, "青枫")))
            self.assertEqual(discovery.resume(db, self.reader, self.s.encoder, "继续青枫项目"), set())
        refs = self.panel()["conflicts"]
        self.assertEqual({refs[0]["left"], refs[0]["right"]}, {a["id"], b["id"]})
        self.change("reject", [b["id"]])
        self.assertFalse(self.panel()["conflicts"])

    def test_different_subjects_topics_and_foreign_branches_do_not_close(self):
        self.add(1, "阻塞：缺少证书。图形服务部署在甲机。")
        self.add(2, "计算服务部署在乙机。已解决阻塞：缺少证书链。")
        self.put("其他", body="已解决阻塞：缺少证书。", record=dict(topic="青枫", branch="fix/B"))
        self.put("另一项目", body="已解决阻塞：缺少证书。", record=dict(topic="红枫"))
        self.assertFalse(self.panel()["conflicts"])
        self.assertEqual(len(self.panel()["blockers"]), 1)

    def test_formal_and_automatic_unknown_claims_share_the_same_scope(self):
        self.put("说明", body="图形服务部署在乙机。", kind="fact", record=dict(topic="青枫"))
        self.add(1, "图形服务部署在甲机。")
        self.add(2, "目标：缩短构建时间。")
        result = self.panel()
        self.assertTrue(result["conflicts"])
        self.assertFalse(result["environment"])
        self.assertTrue(result["goal"])

    def test_mixed_note_never_confirms_planned_fragment(self):
        self.put("回执", body="测试通过，下一步计划发布。", kind="event",
                 record=dict(topic="青枫", stage="tested", certainty="confirmed", evidence="测试回执"))
        panel = self.panel()
        result, = panel["progress"]
        todo, = panel["todos"]
        self.assertEqual((result["stage"], result["text"]), ("tested", "测试通过"))
        self.assertEqual((todo["stage"], todo["certainty"]), ("unknown", "reported"))
        self.assertEqual(todo["sources"][0]["evidence"], todo["text"])
        self.assertEqual(panel["changes"][0]["stage"], "unknown")
