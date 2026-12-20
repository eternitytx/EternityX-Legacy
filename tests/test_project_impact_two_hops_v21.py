"""Only current, authorized deployment receipts may connect two directed hops."""
from unittest.mock import patch

import project_discovery as discovery
import project_evidence
import project_handover
from test_project_discovery import DiscoveryFixture


class ImpactPaths(DiscoveryFixture):
    def setUp(self):
        super().setUp()
        self.a = self.entity("索引服务")
        self.b = self.entity("检索平台")
        self.c = self.entity("东机")

    def entity(self, title, branch="", **fields):
        return self.put(title, kind="entity", body="分支 " + branch if branch else "独立实体。", **fields)

    def edge(self, source, target, topic="青枫", verb="已部署在", branch="", **fields):
        return self.put("部署回执", **(dict(
            kind="fact", body=source["title"] + verb + target["title"] + "。",
            related=[source["id"], target["id"]], record=dict(topic=topic, branch=branch),
        ) | fields))

    def impact(self, target=None, branch="", actor=None):
        return discovery.manage(self.s, actor or self.admin, discovery.Action(
            op="impact", id=(target or self.c)["id"], branch=branch))["relations"]

    def paths(self, *args, **kw):
        return [item for item in self.impact(*args, **kw) if item["kind"] == "indirect"]

    def test_two_projects_two_receipts_one_scope_and_no_third_hop(self):
        self.edge(self.entity("前端服务"), self.a)
        first = self.edge(self.a, self.b)
        second = self.edge(self.b, self.c, "红枫")
        with patch.object(project_evidence, "visible_scope", wraps=project_evidence.visible_scope) as scope:
            direct, clue = self.impact()
            self.assertEqual(scope.call_count, 1)
        self.assertEqual(direct["kind"], "deployed_on")
        self.assertNotIn("path", direct)
        self.assertEqual((clue["kind"], clue["status"], clue["topic"], clue["branch"]),
                         ("indirect", "inferred", "青枫", ""))
        self.assertEqual((clue["source"], clue["target"]), (self.a["id"], self.c["id"]))
        left, right = clue["path"]
        self.assertEqual((left["topic"], right["topic"]), ("青枫", "红枫"))
        self.assertEqual(right, direct)
        self.assertEqual((left["target"], left["target_revision"]), (right["source"], right["source_revision"]))
        for edge, receipt in zip(clue["path"], (first, second)):
            self.assertEqual((edge["note"], edge["revision"], edge["evidence"]),
                             (receipt["id"], 1, receipt["body"].rstrip("。")))
        self.assertFalse(self.impact(actor=self.other))
        with self.s.db() as db:
            self.assertFalse(any(k.startswith("_") for k in discovery.handover(db, self.reader, None, "青枫")))

    def test_change_current_revision_then_withdraw_either_receipt(self):
        left = self.edge(self.a, self.b)
        right = self.edge(self.b, self.c)
        self.assertEqual(len(self.paths()), 1)
        self.entity("检索平台", id=self.b["id"], revision=1)
        self.edge(self.a, self.b, id=left["id"], revision=1)
        path = self.paths()[0]["path"]
        self.assertEqual((path[0]["revision"], path[0]["target_revision"], path[1]["source_revision"]), (2, 2, 2))
        self.edge(self.a, self.b, id=left["id"], revision=2, status="archived")
        self.assertEqual([item["kind"] for item in self.impact()], ["deployed_on"])
        self.edge(self.b, self.c, id=right["id"], revision=1, status="draft")
        self.assertFalse(self.impact())

    def test_writer_revocation_and_middle_entity_lock(self):
        writer = self.key("a", "Writer", "write")
        first = self.edge(self.a, self.b, actor=writer)
        self.edge(self.b, self.c)
        self.assertTrue(self.paths())
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (writer["id"],))
        self.assertFalse(self.paths())
        self.assertNotIn(first["id"], str(self.impact()))
        self.edge(self.a, self.b)
        self.assertTrue(self.paths())
        with self.s.db(True) as db:
            import evolution
            evolution.handle(db, self.admin, dict(op="evolution.layer", id=self.b["id"], revision=1, layer="L0"))
        self.assertFalse(self.impact())

    def test_exact_branch_same_name_not_identity(self):
        a, b, c = [self.entity(name, "fix/A") for name in ("索引服务", "检索平台", "东机")]
        other = self.entity("检索平台", "fix/A")
        self.edge(a, other, branch="fix/A")
        self.edge(b, c, branch="fix/A")
        self.assertFalse(self.paths(c, "fix/A"))
        self.edge(self.entity("构建服务", "fix/A"), b, branch="fix/B")
        self.assertFalse(self.paths(c, "fix/A"))
        self.edge(self.entity("日志服务", "fix/A"), b, branch="fix/A")
        self.assertEqual(len(self.paths(c, "fix/A")), 1)
        for branch in ("", "fix/a", "fix/B"):
            self.assertFalse(self.impact(c, branch))

    def test_planning_preference_description_unlinked_and_cycle(self):
        self.edge(self.b, self.c)
        self.edge(self.a, self.b, verb="计划部署到")
        self.edge(self.a, self.b, kind="preference")
        self.edge(self.a, self.b, body="描述举例。索引服务已部署在检索平台。")
        self.edge(self.a, self.b, related=[])
        self.edge(self.a, self.b, body="记录明确关联。")
        self.edge(self.a, self.b, status="draft")
        self.assertFalse(self.paths())
        self.edge(self.c, self.b)
        self.assertFalse(self.paths())
        self.assertFalse(self.paths(self.b))
        self.assertIn("planned_on", {item["kind"] for item in self.impact(self.b)})

    def test_alternate_target_and_three_node_cycle(self):
        self.edge(self.a, self.b)
        self.edge(self.b, self.c)
        self.assertTrue(self.paths())
        other = self.entity("西机")
        record = self.edge(self.b, other, topic="红枫")
        self.assertFalse(self.paths())
        self.edge(self.b, other, topic="红枫", id=record["id"], revision=1, status="archived")
        self.assertTrue(self.paths())
        self.edge(self.c, self.a)
        self.assertFalse(self.paths())

    def test_inconsistent_middle_revision_cannot_join(self):
        def edge(source, target, rev):
            return dict(source=source, source_revision=rev, target=target, target_revision=1,
                        kind="deployed_on", status="explicit", branch="", occurred=1)
        panels = {"工程": {"_deployments": [edge("a", "b", 1), edge("b", "c", 2)]}}
        self.assertFalse(list(project_handover.indirect(panels, "c", "")))

    def test_plan_at_second_hop_is_only_a_direct_plan(self):
        self.edge(self.a, self.b)
        self.edge(self.b, self.c, verb="计划部署到")
        direct, = self.impact()
        self.assertEqual(direct["kind"], "planned_on")
        self.assertNotIn("path", direct)

    def test_pending_then_owner_review_and_exclusion(self):
        self.change("enable")
        self.edge(self.b, self.c, topic="红枫")
        peer = self.put("青枫项目的部署回执", kind="fact", body="索引服务已部署在检索平台。",
                        related=[self.a["id"], self.b["id"]])
        discovery.tick(self.s)
        self.assertFalse(self.paths())
        self.change("accept", [peer["id"]])
        self.assertEqual(len(self.paths()), 1)
        self.change("reject", [peer["id"]])
        self.assertFalse(self.paths())

    def test_duplicate_receipts_do_not_multiply_paths(self):
        for _ in range(2):
            self.edge(self.a, self.b)
            self.edge(self.b, self.c)
        rows = self.impact()
        self.assertEqual([item["kind"] for item in rows], ["deployed_on", "deployed_on", "indirect"])

    def test_studio_serialized_explicit_hops_and_inferred_path(self):
        self.edge(self.a, self.b, verb="已部署到")
        self.edge(self.b, self.c, verb="已部署于", topic="红枫",
                  record=dict(topic="红枫", certainty="confirmed", evidence="本人核验回执"))
        token = self.s.issue("a", "space", "Studio", "studio", True)

        def read(**payload):
            response = self.api.post("/v1/studio/discovery", json=payload,
                                     headers={"Authorization": "Bearer " + token})
            self.assertEqual(response.status_code, 200)
            return response.json()

        direct, path = read(op="impact", id=self.c["id"])["relations"]
        upstream, = read(op="impact", id=self.b["id"])["relations"]
        self.assertEqual(path["path"], [upstream, direct])
        self.assertEqual((path["kind"], path["status"]), ("indirect", "inferred"))
        for edge in path["path"]:
            self.assertEqual((edge["kind"], edge["status"]), ("deployed_on", "explicit"))
            panel = read(op="handover", topic=edge["topic"])["handover"]
            single, = [e for e in panel["relations"] if e["id"] == edge["id"]]
            self.assertEqual(single["status"], "explicit")

    def test_summary_unspecified_tense_and_plan_cannot_be_explicit_hops(self):
        self.edge(self.b, self.c)
        self.edge(self.a, self.b, verb="部署在")
        self.edge(self.a, self.b, verb="计划部署到")
        self.edge(self.a, self.b, kind="preference")
        self.edge(self.a, self.b, body="索引服务已部署在检索平台。另有计划。")
        self.edge(self.a, self.b, record=dict(topic="青枫", evidence="自动摘要"))
        self.put("部署摘要", body="索引服务已部署在检索平台。", kind="event",
                 related=[self.a["id"], self.b["id"]], record=dict(topic="青枫"))
        self.edge(self.a, self.b, body="仅为普通引用。")
        self.assertFalse(self.paths())
        single = self.impact(self.b)
        self.assertEqual({e["kind"] for e in single}, {"planned_on", "deployed_on"})
        self.assertTrue(all(e["status"] == "inferred" for e in single))
