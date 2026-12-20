"""One private in-memory plan reconstructed against a synthetic Store."""
import json
from unittest.mock import patch

import curator
import curator_store
import project_discovery as discovery
from test_project_discovery import DiscoveryFixture


class DerivedRead(DiscoveryFixture):
    def test_only_linked_current_private_background(self):
        self.change("enable")
        cards, plans = {}, {}
        for i, (state, meta, branch) in enumerate((
                ("linked", False, ""), ("candidate", False, ""),
                ("linked", True, ""), ("linked", False, "dev"))):
            row = self.put(f"采样资料{i}", body=("分支 dev。" if branch else "") + "记录测绘进展。")
            uid = row["id"]
            cards[uid] = dict(row, branch=branch, metadata=meta, record=None)
            plans[uid] = dict(project=dict(name="北湾测绘", state=state, reason="同范围依据", supports=[]))
        first, _, _, dev = cards
        with self.s.db(True) as db:
            db.executescript(curator_store.SCHEMA)
            for uid, plan in plans.items():
                db.execute("INSERT INTO curator_plans VALUES('space','a',?,1,1,?,1,?)",
                           (uid, uid, json.dumps(plan)))
        with patch.object(curator, "materialized", create=True, return_value=(cards, plans)) as live:
            group, = self.view()["groups"]
            self.assertEqual({r["id"] for r in group["links"] if r["derived"]}, {first, dev})
            point, = group["handover"]["changes"]
            self.assertEqual((point["id"], point["stage"], point["certainty"]), (first, "unknown", "reported"))
            with self.s.db() as db:
                panel = discovery.handover(db, self.reader, self.s.encoder, "北湾测绘", branch="dev")
                self.assertEqual([p["id"] for p in panel["changes"]], [dev])
                live.reset_mock()
                self.assertFalse(list(discovery.context(db, self.reader, self.s.encoder, "另一项目")))
                self.assertFalse(list(discovery.context(db, self.other, self.s.encoder, "北湾测绘")))
                live.assert_not_called()
            self.put("新修订", id=first, revision=1)
            self.assertFalse(self.view()["groups"][0]["handover"]["changes"])
