"""Integrated control, lifecycle, local search and real queue with synthetic model replies."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
import unittest
from unittest.mock import patch
import json
import time

import agent_models
import keeper_state
import snapshots
from memory import Store
import test_agent_pipeline as pipeline

DESK = "/v1/studio/caretaker"
QUERY = "样本复核"


class Keeper(unittest.TestCase):
    setUp = pipeline.Pipeline.setUp
    respond = pipeline.Pipeline.respond
    post = pipeline.Pipeline.post
    note = pipeline.Pipeline.note
    sample = pipeline.Pipeline.sample

    def desk(self, op, status=200, **kw):
        response = self.http.post(DESK, json=dict(op=op, **kw))
        self.assertEqual(response.status_code, status, response.text[:450])
        return response.json()

    def issue(self):
        self.api = self.s.issue("A", "one", "Hermes", "read", True)
        self.uid = self.s.auth(self.api)["id"]

    def ask(self, depth="deep", status=200, path="/v1/consult"):
        r = self.http.post(
            path,
            headers={"Authorization": "Bearer " + self.api},
            json=dict(query=QUERY, depth=depth),
        )
        self.assertEqual(r.status_code, status, r.text[:300])
        return r.json()

    def allow(self):
        self.desk("automation", enabled=False, cloud=True)
        self.desk("client.grant", id=self.uid, enabled=True)

    def test_graph_snapshot_scoped_read_only_projection(self):
        first = self.note("示例内容不要放到关系快照", "备份规范")
        second = self.note("引用《备份规范》", "验收清单")
        self.note("未生效", "草稿", status="draft")
        self.issue()
        preview = self.desk("atlas.preview")
        self.desk("atlas.apply", fingerprint=preview["fingerprint"])
        data = self.desk("graph.snapshot")
        self.assertEqual({i["id"] for i in data["items"]}, {first["id"], second["id"]})
        self.assertNotIn("示例内容", json.dumps(data, ensure_ascii=False))
        self.assertTrue(any(
            e["source"] == second["id"] and e["target"] == first["id"]
            and e["kind"] == "cites" and e["status"] == "inferred"
            for e in data["edges"]
        ))
        self.assertEqual(data, self.desk("graph.snapshot"))
        self.assertEqual(self.http.post(
            DESK, headers={"Authorization": "Bearer " + self.api}, json={"op": "graph.snapshot"}
        ).status_code, 403)
        self.post("private", enabled=True, note=first["id"], revision=1)
        self.assertNotIn(first["id"], [i["id"] for i in self.desk("graph.snapshot")["items"]])
        self.assertFalse(self.calls)

    def test_isolation_permissions_and_local_only(self):
        self.issue()
        note = self.sample()
        self.assertFalse(self.desk("overview")["automation"]["cloud"])
        self.ask(status=403)
        self.desk("client.grant", 403, id=self.uid, enabled=True)
        self.desk("automation", enabled=False, cloud=True)
        self.ask(status=403)
        self.assertEqual(
            self.http.post(
                DESK,
                headers={"Authorization": "Bearer " + self.api},
                json=dict(op="overview"),
            ).status_code,
            403,
        )
        self.desk("client.grant", id=self.uid, enabled=True)
        self.assertTrue(self.ask("explore", path="/v1/ask")["sources"])
        self.assertTrue(self.ask("fast")["sources"])
        self.post("private", enabled=True, note=note["id"], revision=1)
        self.ask()
        self.assertFalse(self.model.called)
        self.desk("automation", enabled=False, cloud=False)
        self.desk("automation", enabled=False, cloud=True)
        self.ask(status=403)
        other = self.s.auth(self.s.issue("B", "one", "Other", "read", True))
        self.desk("client.grant", 403, id=other["id"], enabled=True)

    def test_progressive_checked_and_usage(self):
        self.issue()
        self.sample()
        self.allow()
        self.model.side_effect = [
            pipeline.reply("flash", "决定：全部上线。"),
            pipeline.reply("astra"),
        ]
        result = self.ask()
        self.assertEqual(self.model.call_count, 2, result)
        self.assertIn("[1]", result["answer"])
        self.assertNotIn("全部上线", result["answer"])
        rows = self.desk("usage.report")["rows"]
        self.assertEqual(sum(r["inputs"] for r in rows), 280)
        self.assertEqual(sum(r["outputs"] for r in rows), 80)
        self.assertEqual({r["goal"] for r in rows}, {"question"})
        self.assertEqual(
            {r["model"] for r in rows}, {v[-1] for v in agent_models.VERSIONS.values()}
        )
        self.assertNotIn(QUERY, json.dumps(self.desk("overview"), ensure_ascii=False))
        self.assertTrue(self.post("overview")["limits"]["unlimited"])

    def test_health_uses_only_actual_replies_for_current_owner(self):
        import keeper

        self.issue()
        self.sample()
        self.allow()
        before = self.desk("overview")
        from http_api import VERSION
        self.assertEqual(before["release"], VERSION)
        self.assertIsNone(before["health"]["flash"]["status"])
        self.model.assert_not_called()
        self.model.side_effect = agent_models.CallError("timeout")
        result = self.ask("smart")
        self.assertTrue(result["sources"])
        self.assertIn("timeout", str(result["steps"]))
        health = self.desk("overview")["health"]
        self.assertTrue(health["flash"]["configured"])
        self.assertTrue(health["flash"]["last"])
        self.assertIsNone(health["flash"]["model"])
        self.assertEqual(health["flash"]["diagnostic"], "timeout")
        self.assertEqual(health["flash"]["status"], "error")
        missing = self.desk("usage.report")["rows"][0]
        self.assertEqual(missing["missing"], 1)
        self.assertIsNone(missing["inputs"])
        self.assertIsNone(missing["outputs"])
        with self.s.db() as db:
            for who in (("one", "B"), ("two", "A")):
                self.assertIsNone(keeper.provider_health(db, who, {})["flash"]["last"])
        self.model.side_effect = self.respond
        self.ask("smart")
        latest = self.desk("overview")["health"]["flash"]
        self.assertEqual(latest["model"], agent_models.VERSIONS["flash"][-1])
        self.assertEqual(latest["status"], "ok")
        self.assertIsNone(latest["diagnostic"])

    def test_no_cloud_preview_or_dispatch_of_local_fragments(self):
        self.issue()
        self.allow()
        for marker in ("~/Documents/QA", "smb://disk.local", "禁止外发", "凭据"):
            n = self.note("决定：每周五复核样本。\n位置：" + marker, "样本复核")
            self.post(
                "preview",
                400,
                mode="flash",
                goal="organize",
                notes=[dict(id=n["id"], revision=1)],
            )
        self.ask("deep")
        self.model.assert_not_called()

    def test_mcp_real_consult_handler(self):
        self.issue()
        self.sample()
        self.allow()
        headers = {
            "Authorization": "Bearer " + self.api,
            "Accept": "application/json, text/event-stream",
            "X-Recall-Consult": "1",
            "Host": "127.0.0.1:19741",
        }
        rpc = dict(
            jsonrpc="2.0",
            id=7,
            method="tools/call",
            params=dict(
                name="recall_consult",
                arguments=dict(query=QUERY, consent=True, depth="smart"),
            ),
        )
        response = self.http.post("/mcp", headers=headers, json=rpc)
        result = response.json()["result"]["structuredContent"]
        self.assertIn("[1]", result["answer"])
        self.assertEqual(self.model.call_count, 1)
        self.desk("client.grant", id=self.uid, enabled=False)
        self.assertTrue(
            self.http.post("/mcp", headers=headers, json=rpc).json()["result"]["isError"]
        )
        self.assertEqual(self.model.call_count, 1)

    def test_unlimited_preserves_accounting_and_legacy_limits(self):
        self.issue()
        self.sample()
        self.allow()
        overview = self.post("overview")
        limits = overview["limits"]
        limits["flash"].update(calls=0, tokens=0)
        limits["task_tokens"] = 0
        self.post("settings", limits=limits, previous=overview["previous"])
        self.ask("smart")
        self.assertEqual(self.model.call_count, 1)
        del limits["unlimited"]
        updated = self.post("settings", limits=limits, previous=self.post("overview")["previous"])
        self.assertFalse(updated["limits"]["unlimited"])
        self.ask("smart")
        self.assertEqual(self.model.call_count, 1)
        self.assertEqual(self.desk("usage.report")["rows"][0]["calls"], 1)

    def test_revocation_mid_call_cancels_and_accounts(self):
        self.issue()
        self.sample()
        self.allow()
        entered, release = Event(), Event()

        def hold(*_args):
            entered.set()
            release.wait(4)
            return pipeline.reply("flash")

        self.model.side_effect = hold
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.ask, status=403)
            try:
                self.assertTrue(entered.wait(3))
                self.desk("client.grant", id=self.uid, enabled=False)
            finally:
                release.set()
            future.result(timeout=4)
        for _ in range(50):
            rows = self.desk("usage.report")["rows"]
            if rows and not rows[0]["missing"]:
                break
            time.sleep(0.05)
        self.assertEqual((rows[0]["inputs"], rows[0]["ok"], self.model.call_count), (140, 0, 1))

    def test_local_maintenance_and_backup(self):
        self.issue()
        self.sample()
        self.allow()
        goal = self.desk("goal.add", text="核对决定")["goals"][0]
        self.desk("goal.finish", id=goal["id"])
        self.desk("goal.finish", 400, id=goal["id"])
        self.desk("automation", enabled=True, cloud=True)
        keeper_state.tick(self.s)
        self.assertTrue(self.desk("atlas.tree")["nodes"])
        self.assertFalse(self.model.called)
        self.assertTrue(self.desk("evolution.overview")["items"])
        self.note("每周六再复查。", "巡检复查")
        keeper_state.tick(self.s)
        self.assertEqual(len(self.desk("atlas.tree")["items"]), 2)
        snapshots.backup(self.s, self.root / "copy")
        snapshots.restore(self.root / "copy", self.root / "restored", pipeline.Encoder())
        restored = Store(self.root / "restored", pipeline.Encoder())
        with restored.db() as db:
            for table in ("keeper_settings", "keeper_requests", "keeper_grants"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT state FROM keeper_goals").fetchone()[0], "done")

    def test_maintenance_rollback(self):
        self.sample()
        with patch("adaptation.tick", side_effect=ValueError("rollback")):
            self.desk("run", 400)
        self.assertFalse(self.desk("atlas.tree")["items"])
        self.desk("run")
        self.assertTrue(self.desk("atlas.tree")["items"])
        self.desk("automation", 400, enabled=1, cloud=False)
        self.desk("consult", 400, query=QUERY, owner="B")

    def test_shared_experience_reaches_readers_and_retracts(self):
        n = self.note("升级前先备份，再验证。", "收件复盘", kind="experience")
        user = self.s.auth(self.s.issue("B", "one", "Other", "read", False))
        card = self.desk("adaptation.overview")["candidates"][0]
        data = {key: card[key] for key in ("id", "revision", "fingerprint")}
        grant = self.desk("adaptation.grant", **data, confirm=True)
        self.assertFalse(self.s.search(user, "升级"))
        self.desk("run")
        hits = self.s.search(user, "升级")
        self.assertEqual(len(hits), 1)
        self.assertNotIn(n["id"], str(hits))
        self.assertNotIn(n["title"], str(hits))
        self.assertEqual(self.s.read(user, hits[0]["id"])["owner"], "A")
        viewer = self.s.auth(self.s.issue("B", "one", "Studio", "studio", True))
        trace = self.s.state(viewer)["calls"][0]["trace"]
        self.assertEqual((trace["indexed"], trace["shared"], trace["returned"]), (0, 1, 1))
        self.desk("adaptation.revoke", id=grant["id"])
        self.assertFalse(self.s.search(user, "升级"))
        with self.assertRaises(LookupError):
            self.s.read(user, hits[0]["id"])

    def test_supersession_filtered_before_search_limit(self):
        self.issue()
        a = self.sample()
        self.note("之后复核样本。", "样本复核细则")
        with patch("evolution.hints", return_value={a["id"]: 0}):
            for auto in (True, False):
                hits = self.s.search(self.c, QUERY, 1, automatic=auto)
                self.assertEqual(len(hits), 1)
                self.assertNotEqual(hits[0]["id"], a["id"])
            self.assertNotIn(a["id"], [n["id"] for n in self.ask(path="/v1/ask")["sources"]])
