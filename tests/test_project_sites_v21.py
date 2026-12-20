"""Location clues remain scoped to current evidence without creating entities."""
import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class Sites(DiscoveryFixture):
    def query(self, topic="青枫", branch="", actor=None):
        return discovery.manage(self.s, actor or self.admin,
                                discovery.Action(op="handover", topic=topic, branch=branch))["handover"]

    def test_pilot_current_revision_only(self):
        self.change("enable")
        def place(name, **fields):
            note = self.put("青枫项目的试运行位置", body="青枫项目的试运行位置为" + name, kind="decision", **fields)
            discovery.tick(self.s)
            return note["id"]
        uid = place("甲机")
        self.assertEqual(self.query()["sites"][0]["name"], "甲机")
        place("乙机", id=uid, revision=1)
        panel = self.query()
        self.assertNotIn("甲机", str(panel))
        self.assertEqual(panel["sites"], self.view()["groups"][0]["handover"]["sites"])
        site, = panel["sites"]
        self.assertRegex(site["id"], "^[a-f0-9]{64}$")
        link, = site["links"]
        self.assertEqual((site["name"], site["kind"], link["kind"], link["subject"],
                          link["note"], link["revision"], link["evidence"]),
                         ("乙机", "device", "pilot", "青枫项目", uid, 2, "青枫项目的试运行位置为乙机"))
        self.assertFalse(panel["entities"] or panel["relations"])
        with self.s.db() as db:
            self.assertEqual(discovery.evidence(db, self.reader, None, "青枫")["release"], "unknown")
        self.assertFalse(self.query(actor=self.other)["sites"])
        self.change("reject", [uid])
        self.assertFalse(self.query()["sites"])
        self.change("reset", [uid])
        self.assertEqual(self.query()["sites"], [site])
        self.put("青枫项目的试运行位置", body="青枫项目不在乙机试运行。", kind="decision", id=uid, revision=2)
        discovery.tick(self.s)
        self.assertFalse(self.query()["sites"])

    def test_subjects_plans_branches_and_withdrawal(self):
        writer = self.key("a", "Codex", "write")
        for branch in ("fix/A", "fix/B"):
            self.put("部署计划", body="计算服务计划部署到乙机。", record=dict(topic="青枫", branch=branch))
            self.put("回执", writer, body="图形服务已部署在乙机。", kind="event",
                     record=dict(topic="青枫", branch=branch))
        a, = self.query(branch="fix/A")["sites"]
        b, = self.query(branch="fix/B")["sites"]
        self.assertNotEqual(a["id"], b["id"])
        self.assertCountEqual([x["kind"] for x in a["links"]], ["deployed_on", "planned_on"])
        self.assertFalse(self.query()["sites"])
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (writer["id"],))
        site, = self.query(branch="fix/A")["sites"]
        self.assertEqual([x["kind"] for x in site["links"]], ["planned_on"])

    def test_ambiguity_missing_subject_denial_and_conflicting_sites(self):
        for text in ("青枫项目的试运行位置为甲机或乙机。", "青枫项目的试运行位置为小王。",
                     "甲先生已部署在乙机。", "已部署在甲机。", "如果青枫项目已部署在甲机。",
                     "青枫项目试运行位置未定。", "红枫项目已部署在甲机。", "甲服务可能已部署在甲机。",
                     "图形服务已部署在甲机。", "图形服务已部署在乙机。", "地图服务已部署在甲机。",
                     "地图服务不再部署在甲机。", "青枫项目的试运行位置为甲机，或乙机。"):
            self.put("资料", body=text, record=dict(topic="青枫"))
        self.assertFalse(self.query()["sites"])

    def test_explicit_entities_are_distinct_and_live(self):
        service = self.put("图形服务", kind="entity")["id"]
        host = self.put("乙机", kind="entity")["id"]
        self.put("记录", body="图形服务已部署在乙机。", related=[service, host], record=dict(topic="青枫"))
        panel = self.query()
        self.assertEqual(len(panel["entities"]), 2)
        self.assertNotEqual(panel["sites"][0]["id"], host)
        edge, = discovery.manage(self.s, self.admin, discovery.Action(op="impact", id=host))["relations"]
        self.assertEqual(edge["source"], service)
        self.put("乙机", kind="entity", id=host, revision=1, status="archived")
        self.assertFalse(self.query()["sites"])
