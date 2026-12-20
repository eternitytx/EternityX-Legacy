"""Explicit, private draft reads using isolated client grants and real SQLite."""

import json
from ipaddress import IPv4Network
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import learn_store
import pending_drafts
from http_api import Network, NetworkAPI
from memory import Store
from recall import app_for
from test_store import Stub


class PendingDrafts(unittest.TestCase):
    def setUp(self):
        lab = tempfile.TemporaryDirectory()
        self.addCleanup(lab.cleanup)
        self.store = Store(Path(lab.name), Stub())
        network = Network("192.168.42.40", 19742, (IPv4Network("192.168.42.0/24"),))
        gateway = NetworkAPI(app_for(self.store, 19741, network), self.store, 19741, network)

        async def remote(scope, receive, send):
            if scope["type"] == "http":
                scope.update(server=(network.address, network.port), client=("192.168.42.45", 8261))
            await gateway(scope, receive, send)

        self.http = self.enterContext(TestClient(remote, base_url=network.url))
        self.key = self.grant()
        self.author = self.store.auth(self.store.issue("a", "A", "Studio", "studio", True))
        self.generic = self.store.issue("a", "A", "Codex", "write", True, network=True)
        self.proposal = self.store.save(self.store.auth(self.generic), dict(
            title="演示方案", body="色号 ＢＬＵＥ。仅供待审核对。", status="draft", event_id="receipt-1"))

    def grant(self, user="a", project="A", channel="codex"):
        key = self.store.issue(user, project, "Codex", "write", True, network=True)
        uid = self.store.auth(key)["id"]
        with self.store.db(True) as db:
            learn_store.bind(db, (project, user), uid, True, channel, "演示设备")
            learn_store.pin(db, (project, user), uid, "b"*64)
        return key

    def call(self, key, name="", **args):
        data = dict(jsonrpc="2.0", id=1, method="tools/call" if name else "tools/list",
                    params=dict(name=name, arguments=args) if name else {})
        reply = self.http.post("/mcp", json=data, headers={
            "Authorization": "Bearer " + key, "Accept": "application/json, text/event-stream"})
        self.assertEqual(reply.status_code, 200)
        return reply.json()["result"]

    def result(self, name, **args):
        r = self.call(self.key, name, **args)
        self.assertFalse(r["isError"])
        return json.loads(r["content"][0]["text"])

    def test_explicit_mcp_only(self):
        uid = self.proposal["id"]
        for key, enabled in [(self.generic, False), (self.key, True), (self.grant(channel="hermes"), False)]:
            tools = {t["name"]: t for t in self.call(key)["tools"]}
            for name in ("recall_search", "recall_read"):
                fields = tools[name]["inputSchema"]["properties"]
                self.assertEqual("drafts" in fields["target"]["enum"], enabled)
            grants = self.http.get("/v1/capabilities", headers={"X-API-Key": key}).json()
            self.assertEqual("draft_search" in grants["features"], enabled)
        with patch.object(self.store.encoder, "encode", side_effect=AssertionError("draft embedding")):
            results = self.result("recall_search", target="drafts", query="方案 blue")
            self.assertEqual(results["total"], 1)
            self.assertEqual(results["items"][0]["id"], uid)
            self.assertNotIn("body", results["items"][0])
            result = self.result("recall_read", target="drafts", memory_id=uid)
            self.assertEqual(result["body"], self.proposal["body"])
            self.assertEqual((result["scope"], result["status"]), ("private", "draft"))
            self.assertFalse({"idem", "origin", "related", "client"} & result.keys())
        with self.store.db() as db:
            for table in ("calls", "indexdb.vectors", "keywords"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.assertEqual(self.result("recall_search", query="演示方案")["items"], [])
        self.assertTrue(self.call(self.key, "recall_read", memory_id=uid)["isError"])
        self.assertEqual(self.http.post("/v1/context", headers={"X-API-Key": self.key},
                                        json={"query":"演示方案"}).json()["items"], [])

    def test_boundaries(self):
        path = "/v1/drafts/" + self.proposal["id"]
        for key, code in [(self.grant("b"), 404), (self.grant(project="B"), 404),
                          (self.generic, 403), (self.grant(channel="hermes"), 403),
                          (self.store.issue("a", "A", "Codex", "read", True, network=True), 403)]:
            hdr = {"X-API-Key":key}
            self.assertEqual(self.http.get(path, headers=hdr).status_code, code)
            res = self.http.post("/v1/drafts/search", headers=hdr, json={"query":""})
            if code == 404:
                self.assertEqual(res.json()["total"], 0)
            else:
                self.assertEqual(res.status_code, code)
            self.assertNotIn("演示方案", json.dumps(self.call(key, "recall_search", target="drafts", query=""),
                                                    ensure_ascii=False))
        for args in ({"owner":"hidden"}, {"project":"hidden"}, {"scope":"shared"}, {"limit":21},
                     {"limit":True}, {"cursor":"hidden"}, {"query":"  "}, {"query":"token=hiddensecret"}):
            r = self.call(self.key, "recall_search", **dict({"query":"","target":"drafts"}, **args))
            self.assertTrue(r["isError"])
            self.assertNotIn("hidden", str(r))
        actor = self.store.auth(self.key)
        with self.store.db(True) as db:
            db.execute("UPDATE learn_installations SET paused=1 WHERE client=?", (actor["id"],))
        self.assertTrue(self.call(self.key, "recall_search", target="drafts", query="")["isError"])
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (actor["id"],))
        with self.assertRaises(PermissionError):
            pending_drafts.search(self.store, actor, "")

    def test_masked_fields_do_not_become_search_or_read_results(self):
        hidden = "只在本地显示的片段"
        n = self.store.save(self.author, dict(title="临时凭据", body=hidden, status="draft"))
        with patch.object(pending_drafts, "known", side_effect=lambda text: hidden in text):
            self.assertEqual(self.result("recall_search", target="drafts", query="本地显示")["total"], 0)
            self.assertNotIn(hidden, str(self.result("recall_search", target="drafts", query="")))
            row = self.result("recall_read", target="drafts", memory_id=n["id"])
            self.assertNotIn(hidden, row["body"])
        self.store.save(self.author, dict(id=n["id"], revision=1, title=n["title"], body=hidden, status="archived"))
        self.assertTrue(self.call(self.key, "recall_read", target="drafts", memory_id=n["id"])["isError"])

    def test_pagination_and_review_race(self):
        for i in range(21):
            self.store.save(self.author, dict(title=f"色卡 {i}", body=f"批次 {i}", status="draft"))
        headers = {"X-API-Key": self.key}

        def page(cursor=""):
            return self.http.post("/v1/drafts/search", headers=headers, json=dict(query="", limit=20, cursor=cursor))

        first = page().json()
        self.assertEqual((first["total"], len(first["items"])), (22, 20))
        cursor = first["next_cursor"]
        second = page(cursor).json()
        self.assertEqual(len({x["id"] for x in first["items"] + second["items"]}), 22)
        self.assertIsNone(second["next_cursor"])
        self.assertTrue(self.call(self.key, "recall_search", target="drafts", query="色卡", cursor=cursor)["isError"])
        uid = self.proposal["id"]
        self.store.save(self.author, dict(id=uid, revision=1, title="确认后", body="已完成审核", status="active"))
        self.assertEqual(page(cursor).status_code, 409)
        self.assertEqual(self.http.get("/v1/drafts/"+uid, headers=headers).status_code, 404)
        self.assertEqual(self.http.get("/v1/memories/"+uid, headers=headers).status_code, 200)
        self.assertEqual(page().json()["total"], 21)
