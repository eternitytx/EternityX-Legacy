"""Historical records without named project markers or formal dossiers."""
from unittest.mock import patch

import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class DualAnchors(DiscoveryFixture):
    def setUp(self):
        super().setUp()
        self.change("enable")
        self.writer = self.key("a", "Writer", "write")

    def seed_pair(self, name="青枫看板", actor=None, branch=""):
        tail = "分支 " + branch + "。" if branch else ""
        first = self.put(name + "构建甲", actor=actor, body="仓库代号 pine-kit。构建模块已完成。" + tail)
        second = self.put(name + "构建乙", actor=actor, body="仓库代号 pine-kit。完成第一轮联调。" + tail)
        return first["id"], second["id"]

    def links(self):
        discovery.tick(self.s)
        return {item["id"]: item for group in self.view()["groups"] for item in group["links"]}

    def test_no_strong_markers_propose_only_then_recheck_both_versions(self):
        a, b = self.seed_pair()
        code = self.put("回执", body="工具 pine-kit 已发布。")["id"]
        service = self.put("检索服务", kind="entity", body="仅限青枫看板。索引服务配置。")["id"]
        pref = self.put("表格样式", kind="preference", body="适用范围：青枫看板。默认使用短句。")["id"]
        ref = self.put("合并回执", body="已提交构建。", related=[b])["id"]
        with patch.object(self.s.encoder, "encode", side_effect=AssertionError("read must not encode")):
            links = self.links()
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT max(strength) FROM discovery_index").fetchone()[0], 2)
        for uid in (code, service, pref, ref):
            self.assertEqual((links[uid]["state"], links[uid]["direct"]), ("pending", ""))
            self.assertEqual({r["id"] for r in links[uid]["anchors"]}, {a, b})
        old = self.view()["groups"][0]
        self.assertEqual(old["active"], 2)
        self.assertNotIn(code, str(old["handover"]))
        self.change("accept", [code])
        group = self.view()["groups"][0]
        self.assertEqual(group["active"], 3)
        self.assertIn(code, str(group["handover"]["changes"]))
        self.assertFalse(group["handover"]["progress"] and any(
            p["stage"] == "released" for p in group["handover"]["progress"]))
        self.put("青枫看板构建乙", id=b, revision=1, body="仓库代号 pine-kit。第二轮联调通过。")
        self.assertNotIn(code, str(self.view()["groups"]))
        new = self.links()
        self.assertEqual(new[code]["state"], "pending")
        self.assertNotEqual(links[code]["binding"], new[code]["binding"])
        self.change("reject", [code])
        self.assertEqual(self.links()[code]["state"], "reject")
        self.assertEqual(self.view()["groups"][0]["active"], 2)

    def test_owner_branch_scope_devices_people_and_generic_preferences(self):
        self.seed_pair()
        for title, kind, body in [
            ("青枫看板构建丙", "experience", "构建模块已完成。"),
            ("蓝牙设备", "entity", "仅限青枫看板。设备 pine-kit。"),
            ("检索服务", "entity", "仅限青枫看板。负责人使用 pine-kit。"),
            ("检索服务", "entity", "仅限红枫看板。使用 pine-kit。"),
            ("周报样式", "preference", "默认使用 pine-kit。"),
            ("周报样式", "preference", "仅限青枫看板。所有项目默认使用 pine-kit。"),
            ("回执", "experience", "分支 fix/A，pine-kit 已验证。"),
            ("另项", "experience", "pine-kit 与本项无关。"),
            ("普通回执", "experience", "已验证构建模块。"),
        ]:
            self.put(title, kind=kind, body=body)
        self.put("记录", actor=self.other, body="pine-kit 新版回归。")
        self.assertFalse([l for l in self.links().values() if l.get("anchors")])

    def test_writer_revocation_and_missing_vectors_remove_even_accepted_link(self):
        a = self.put("青枫看板构建甲", self.writer, body="代号 pine-kit。构建模块。")["id"]
        b = self.put("青枫看板构建乙", body="代号 pine-kit。完成联调。")["id"]
        peer = self.put("回执", body="pine-kit 回归结果。")["id"]
        self.assertIn(peer, self.links())
        self.change("accept", [peer])
        with self.s.db() as db:
            self.assertNotIn(peer, str(discovery.groups(db, self.admin, None)))
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.writer["id"],))
        self.assertNotIn(peer, self.links())
        self.assertNotIn(a, self.links())
        self.assertFalse([l for l in self.links().values() if l["id"] == b and l["state"] == "auto"])

    def test_duplicate_batch_and_ambiguous_code_are_not_independent(self):
        self.seed_pair(actor=dict(self.admin, batch="a"*64))
        uid = self.put("记录", body="pine-kit 的回归。")["id"]
        self.assertNotIn(uid, self.links())
        self.seed_pair("白枫看板")
        self.seed_pair("绿枫看板")
        self.assertNotIn(uid, self.links())

    def test_branch_review_is_precise_and_no_similarity_only(self):
        a, b = self.seed_pair(branch="fix/A")
        good = self.put("说明", body="分支 fix/A，pine-kit 回归。")["id"]
        bad = self.put("说明", body="分支 fix/B，pine-kit 回归。")["id"]
        self.assertNotIn(good, self.links())
        self.change("accept", [a, b])
        links = self.links()
        self.assertEqual(links[good]["state"], "pending")
        self.assertNotIn(bad, links)
        self.change("reject", [a])
        self.assertNotIn(good, self.links())

    def test_duplicate_body_and_stale_vector_never_supply_second_vote(self):
        a = self.put("青枫看板构建甲", body="代号 pine-kit。构建完成。")["id"]
        b = self.put("青枫看板构建乙", body="代号 pine-kit，构建完成。")["id"]
        peer = self.put("日志", body="pine-kit 验证结果。")["id"]
        self.assertNotIn(peer, self.links())
        self.put("青枫看板构建乙", id=b, revision=1, body="代号 pine-kit。完成联调。")
        self.assertIn(peer, self.links())
        with self.s.db(True) as db:
            db.execute("UPDATE indexdb.vectors SET rev=99 WHERE id=?", (a,))
        self.assertNotIn(peer, self.links())

    def test_approved_link_carries_two_live_sources_and_reject_survives_edits(self):
        ids = self.seed_pair()
        peer = self.put("联调记录", body="pine-kit 已完成联调。")["id"]
        self.links()
        self.change("accept", [peer])
        item, = [p for p in self.view()["groups"][0]["handover"]["changes"] if p["id"] == peer]
        self.assertEqual({r["id"] for r in item["sources"][0]["anchors"]}, set(ids))
        self.change("reject", [peer])
        self.put("联调记录", id=peer, revision=1, body="pine-kit 已完成第二轮联调。")
        self.assertEqual(self.links()[peer]["state"], "reject")
        self.assertNotIn(peer, str(self.view()["groups"][0]["handover"]))
