"""Synthetic live projections, never an external encoder or a real account."""
from unittest.mock import patch

import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class FormalAnchors(DiscoveryFixture):
    def test_prior_unnamed_record_bound_to_later_reference(self):
        with patch("memory.stamp", return_value="2025-01-01T00:00:00+00:00"):
            peer = self.put("构建回执", body="已通过回归。")
        self.change("enable")
        discovery.tick(self.s)
        anchor = self.put("工程说明", body="当前工程说明。", record=dict(topic="青枫"), related=[peer["id"]])
        link, = self.view()["groups"][0]["links"]
        self.assertEqual((link["state"], link["support"]["id"]), ("pending", anchor["id"]))
        self.change("accept", [peer["id"]])
        self.assertEqual(self.view()["groups"][0]["active"], 1)
        self.put("工程说明", body="当前工程说明。", id=anchor["id"], revision=1, record=dict(topic="青枫"), related=[peer["id"]])
        self.assertEqual(self.view()["groups"][0]["active"], 0)

    def test_same_repo_two_branches_and_duplicate_alias(self):
        self.change("enable")
        self.put("工程资料", body="仓库名墨云。", record=dict(topic="青枫", branch="fix/A"))
        self.put("另一工程", body="仓库名墨云。", record=dict(topic="赤枫", branch="fix/B"))
        peer = self.put("回执", body="分支 fix/A，墨云回归通过。")
        discovery.tick(self.s)
        def topics():
            return [g["topic"] for g in self.view()["groups"] for item in g["links"] if item["id"] == peer["id"]]
        self.assertEqual(topics(), ["青枫"])
        self.put("第三工程", body="仓库名墨云。属于另一个系列。", record=dict(topic="白枫", branch="fix/A"))
        self.assertEqual(topics(), [])


class LivePanel(DiscoveryFixture):
    def panel(self, topic="青枫", branch="", actor=None):
        with self.s.db() as db:
            db.execute("BEGIN")
            return discovery.handover(db, actor or self.reader, self.s.encoder, topic, branch=branch)

    def entity(self, title, **kwargs):
        return self.put(title, kind="entity", **kwargs)["id"]

    def test_shared_device_refresh_and_impact_with_explicit_endpoints(self):
        host = self.entity("东机", body="地址甲")
        service = self.entity("图形服务")
        other = self.entity("计算服务")
        for name, text, uid in (("青枫", "图形服务已部署在东机。", service),
                                ("红枫", "计算服务计划部署到东机。", other)):
            self.put("环境", kind="fact", body=text, record=dict(topic=name), related=[uid, host])
        def impact(actor):
            with self.s.db() as db:
                return discovery.entity_impact(db, actor, None, host)
        self.assertEqual({(x["source"], x["kind"]) for x in impact(self.reader)},
                         {(service, "deployed_on"), (other, "planned_on")})
        self.assertFalse(impact(self.other))
        self.assertFalse(self.panel("红枫")["progress"])
        self.entity("东机", id=host, revision=1, body="地址乙")
        for topic in ("青枫", "红枫"):
            row, = [r for r in self.panel(topic)["entities"] if r["id"] == host]
            self.assertEqual((row["revision"], row["text"]), (2, "地址乙"))
        with self.s.db(True) as db:
            import evolution
            evolution.handle(db, self.admin, dict(op="evolution.layer", id=host, revision=2, layer="L0"))
        self.assertFalse(impact(self.reader))
        self.assertNotIn(host, str(self.panel()))

    def test_explicit_ownership_replacement_ambiguity_and_negative(self):
        a, b = self.entity("甲组"), self.entity("东机")
        c = self.entity("东机", body="同名设备")
        def add(text, ids):
            self.put("关系", body=text, kind="fact", related=ids, record=dict(topic="青枫"))
        add("甲组拥有东机。", [a,b])
        add("甲组拥有东机。", [a,b,c])
        add("甲组未部署在东机。", [a,b])
        add("东机已替代甲组。", [a,b])
        self.assertCountEqual([x["kind"] for x in self.panel()["relations"] if x["kind"] != "related"],
                              ["owns", "supersedes"])

    def test_same_fact_durable_sources_replay_and_revoke(self):
        from memory import Store
        from test_store import Stub
        writer = self.key("a", "Codex", "write")
        fields = dict(kind="fact", body="目标是本地构建。", record=dict(topic="青枫"))
        first = self.put("目标", writer, event_id="replay1", **fields)
        self.put("目标", writer, event_id="replay1", **fields)
        self.put("目标", **fields)
        point, = self.panel()["goal"]
        self.assertEqual(len({s["event"] for s in point["sources"]}), 2)
        self.s = Store(self.root, Stub())
        self.assertEqual(self.panel()["goal"], [point])
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (writer["id"],))
        remaining, = self.panel()["goal"]
        self.assertEqual(point["fact_id"], remaining["fact_id"])
        self.assertNotIn(first["id"], str(remaining))
        self.assertFalse(any(self.panel(actor=self.other).values()))
        self.assertFalse(any(self.panel(actor=dict(self.reader, private=False)).values()))
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.reader["id"],))
        self.assertFalse(any(self.panel().values()))

    def test_conflicts_expiration_correction_and_branch(self):
        def claim(value, **kw):
            return self.put("环境", body="图形服务部署在" + value + "。", kind="fact",
                            record=dict(topic="青枫", branch="fix/A"), **kw)
        first = claim("甲机")
        claim("乙机")
        self.assertFalse(any(self.panel().values()))
        self.assertFalse(any(self.panel(branch="fix/a").values()))
        pending = self.panel(branch="fix/A")
        self.assertTrue(pending["conflicts"])
        self.assertFalse(pending["changes"])
        claim("乙机", id=first["id"], revision=1)
        self.put("有效至 2020-01-01", body="图形服务部署在甲机。", kind="fact",
                 record=dict(topic="青枫", branch="fix/A"))
        now = self.panel(branch="fix/A")
        self.assertFalse(now["conflicts"])
        self.assertNotIn("甲机", str(now))
        self.assertEqual(len(now["environment"][0]["sources"]), 2)

    def test_overview_one_scope_qualified_stages_and_reason(self):
        import project_evidence
        self.change("enable")
        for stage, body in (("decided","决定采用乙，因甲缺少依赖。"), ("tested","回归通过，尚未上线。"),
                            ("accepted","计划验收。"), ("released","计划部署。")):
            self.put("回执", body=body, record=dict(topic="青枫", stage=stage, certainty="confirmed", evidence=body))
        self.put("资料", body="下一步准备工具。", record=dict(topic="红枫"))
        with patch.object(project_evidence, "visible_scope", wraps=project_evidence.visible_scope) as scope:
            panels = {g["topic"]: g["handover"] for g in self.view()["groups"]}
            self.assertEqual(scope.call_count, 1)
        self.assertEqual(panels["青枫"], self.panel())
        self.assertEqual(panels["青枫"]["decisions"][0]["text"], "决定采用乙，因甲缺少依赖。")
        self.assertEqual([p["stage"] for p in panels["青枫"]["progress"]], ["tested"])
        self.assertEqual(panels["红枫"]["todos"][0]["stage"], "unknown")

    def test_same_fragment_different_subjects_case_ambiguity_and_rejection(self):
        for subject in ("图形服务", "计算服务"):
            self.put(subject, body="已通过测试。", kind="event",
                     record=dict(topic="Kite", stage="tested", evidence="回归回执"))
        self.put("说明", body="测试环境。", record=dict(topic="kite"))
        self.assertEqual(len(self.panel("Kite")["progress"]), 2)
        self.assertFalse(self.panel("kite")["progress"])
        with self.s.db() as db:
            self.assertEqual(discovery.resolve(db, self.reader, None, "继续 Kite"), "")
        self.change("enable")
        self.put("项目说明", body="代号白帆。", record=dict(topic="青枫"))
        peer = self.put("白帆记录", body="下一步补齐回执。")
        discovery.tick(self.s)
        self.assertFalse(self.panel()["todos"])
        self.change("accept", [peer["id"]])
        self.assertTrue(self.panel()["todos"][0]["sources"][0]["support"])
        self.change("reject", [peer["id"]])
        self.assertFalse(self.panel()["todos"])
        self.put("白帆记录", id=peer["id"], revision=1, body="下一步重新核对。")
        discovery.tick(self.s)
        self.assertFalse(self.panel()["todos"])

    def test_revoking_same_name_does_not_create_a_typed_edge(self):
        source = self.entity("图形服务")
        target = self.entity("东机")
        duplicate = self.entity("东机", body="另一台")
        self.put("记录", body="图形服务部署在东机。", related=[source, target, duplicate],
                 record=dict(topic="青枫"))
        self.entity("东机", id=duplicate, revision=1, status="archived")
        self.assertFalse([e for e in self.panel()["relations"] if e["kind"] == "deployed_on"])
