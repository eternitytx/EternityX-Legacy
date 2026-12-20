"""Two read-only operations on the existing private Studio route."""
from unittest.mock import patch

from pydantic import ValidationError

import managed_learning
import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class DiscoveryReads(DiscoveryFixture):
    def setUp(self):
        super().setUp()
        self.token = self.s.issue("a", "space", "Studio", "studio", True)

    def post(self, payload, token=None):
        return self.api.post("/v1/studio/discovery", json=payload,
                             headers={"Authorization": "Bearer " + (token or self.token)})

    def seed_branch(self, branch, *, evidence="", suffix="", statement="已部署在"):
        host = self.put("东机", body="分支 " + branch, kind="entity")
        service = self.put("图形服务", body="分支 " + branch + "。" + suffix, kind="entity")
        record = self.put("说明", body="图形服务" + statement + "东机。", kind="fact",
                          related=[service["id"], host["id"]],
                          record=dict(topic="青枫", branch=branch, evidence=evidence))
        return host, service, record

    def test_real_route_bound_to_branch_without_overview_or_writes(self):
        host, service, record = self.seed_branch("fix/A")
        other, _, _ = self.seed_branch("fix/B", statement="计划部署到")
        hand = dict(op="handover", topic="青枫")
        impact = dict(op="impact", id=host["id"])
        with patch.object(discovery, "overview", side_effect=AssertionError("unexpected overview")):
            self.assertFalse(any(self.post(hand).json()["handover"].values()))
            self.assertEqual(self.post(impact).json(), {"relations": []})
            self.assertEqual(self.post(dict(impact, branch="fix/B")).json(), {"relations": []})
            self.assertEqual(self.post(dict(impact, branch="fix/a")).json(), {"relations": []})
            panel = self.post(dict(hand, branch="fix/A")).json()["handover"]
            self.assertEqual([r["id"] for r in panel["changes"]], [record["id"]])
            self.assertNotIn(other["id"], str(panel))
            edge, = self.post(dict(impact, branch="fix/A")).json()["relations"]
            self.assertEqual((edge["source"], edge["kind"], edge["topic"], edge["branch"]),
                             (service["id"], "deployed_on", "青枫", "fix/A"))
            plan, = self.post(dict(impact, id=other["id"], branch="fix/B")).json()["relations"]
            self.assertEqual(plan["kind"], "planned_on")
        with self.s.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM revisions").fetchone()[0], 6)
            self.assertFalse(discovery.enabled(db, ("space", "a")))

    def test_joint_validation_and_authorization(self):
        host, _, _ = self.seed_branch("fix/A")
        impact = dict(op="impact", id=host["id"], branch="fix/A")
        hand = dict(op="handover", topic="青枫", branch="fix/A")
        for payload in (dict(op="impact"), dict(op="handover"), dict(hand, topic=""),
                        dict(hand, branch=" "), dict(hand, branch="x\ny"), dict(hand, topic=" 白"),
                        dict(hand, version=""), dict(hand, provider="flash"), dict(hand, ids=[]),
                        dict(hand, id=host["id"]), dict(impact, topic="青枫"),
                        dict(impact, id="a"*31), dict(impact, id="A"*32), dict(impact, id=None),
                        dict(impact, branch="a"*121), dict(op="accept", branch="fix/A")):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                discovery.Action(**payload)
        other = self.s.issue("b", "space", "Studio", "studio", True)
        reader = self.s.issue("a", "space", "Reader", "read", True)
        for payload in (hand, impact):
            self.assertEqual(self.post(payload, reader).status_code, 403)
            with self.assertRaises(PermissionError):
                discovery.manage(self.s, dict(self.admin, private=False), discovery.Action(**payload))
        self.assertFalse(any(self.post(hand, other).json()["handover"].values()))
        self.assertEqual(self.post(impact, other).json(), self.post(dict(impact, id="0"*32)).json())
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (self.admin["id"],))
        with self.assertRaises(PermissionError):
            discovery.manage(self.s, self.admin, discovery.Action(**impact))

    def test_denied_formal_evidence_expired_subject_and_archived_target(self):
        for branch, kw in (("fix/deny", dict(evidence="该部署不属实")),
                           ("fix/expired", dict(suffix="有效至 2020-01-01")),
                           ("fix/negative", dict(statement="并未部署在")),
                           ("fix/archive", {})):
            host, _, _ = self.seed_branch(branch, **kw)
            if not kw:
                self.put("东机", id=host["id"], revision=1, kind="entity", status="archived")
            result = self.post(dict(op="impact", id=host["id"], branch=branch))
            self.assertEqual(result.json(), {"relations": []}, branch)

    def test_minimal_learning_supports_bound_to_revision(self):
        note = self.put("记录", body="下一步回归。", record=dict(topic="青枫"))
        with self.s.db(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS managed_support (stub TEXT)")
        receipt = dict(event="synthetic", channel="codex", occurred=123)
        with patch.object(managed_learning, "supports", create=True, return_value=[dict(receipt, raw="skip")]) as read:
            panel = self.post(dict(op="handover", topic="青枫")).json()["handover"]
            read.assert_called_once()
            self.assertEqual(read.call_args.args[1:], (("space", "a"), note["id"], 1))
            self.assertEqual(panel["changes"][0]["sources"][0]["supports"], [receipt])
            self.assertEqual(panel["changes"][0]["certainty"], "reported")
