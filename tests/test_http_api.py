"""Exercise the private socket boundary and key lifecycle with synthetic identities only."""

from ipaddress import IPv4Network
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import device_registry as devices
from http_api import Network, NetworkAPI
from http_key import operator_key, clipboard
from memory import Store
from recall import app_for
from snapshots import backup, restore
from test_store import Stub
from vault import Vault


class TestNetwork(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.vault = Vault(self.home, initialize=True)
        self.config = self.vault.root / "config"
        self.config.mkdir(mode=0o700)
        cfg = self.config / "studio.json"
        cfg.write_text('{"user":"a","project":"work"}')
        cfg.chmod(0o600)
        self.s = Store(self.vault.root / "data", Stub())
        self.local = self.s.issue("a", "work", "Local", "write", True)
        self.owner = self.s.issue("a", "work", "Studio", "studio", True)
        self.private = self.s.issue("a", "work", "Remote", "write", True, network=True)
        self.read = self.s.issue("a", "work", "Reader", "read", True, network=True)
        self.shared = self.s.issue("a", "work", "Team", "read", False, network=True)
        self.net = Network("192.168.42.40", 19742, (IPv4Network("192.168.42.0/24"),))
        app = app_for(self.s, 19741, self.net)
        self.gateway = NetworkAPI(app, self.s, 19741, self.net)
        self.peer = "192.168.42.45"
        self.addr = (self.net.address, 19742)

        async def remote(scope, receive, send):
            if scope["type"] == "http":
                scope.update(server=self.addr, client=(self.peer, 12739))
            await self.gateway(scope, receive, send)

        self.http = TestClient(remote, base_url=self.net.url, follow_redirects=False)
        self.http.__enter__()
        self.addCleanup(self.http.__exit__, None, None, None)
        self.bearer = {"Authorization": "Bearer " + self.private}
        self.api = {"X-API-Key": self.private}

    def test_startup_context_requires_private_read_grant_and_separates_admin_surface(self):
        for key, code in ((self.read, 200), (self.private, 403), (self.shared, 403), (self.local, 401)):
            r = self.http.post("/v1/context/start", json={}, headers={"X-API-Key": key})
            self.assertEqual(r.status_code, code)
            if code == 200:
                self.assertEqual(r.json(), {"items": [], "text": ""})
        self.assertEqual(self.http.post("/v1/studio/startup", json={}, headers=self.api).status_code, 404)

    def test_same_label_keeps_separate_receipts_without_guessing_or_enrollment(self):
        who = ("work", "a")
        first = self.s.auth(self.private, network=True)
        second_key = self.s.issue("a", "work", "Remote", "write", True, network=True)
        second = self.s.auth(second_key, network=True)
        third = self.s.auth(self.s.issue("b","work","Remote","write",True,network=True), network=True)
        ids = [first["id"], second["id"]]
        self.s.search(second, "样本", 1)
        self.s.search(third, "样本", 1)
        with self.s.db(True) as db:
            with self.assertRaises(PermissionError):
                devices.label_legacy(db, who, [*ids, third["id"]], computer="样机", harness="codex")
            devices.label_legacy(db, who, ids, computer="样机", harness="codex")
            self.assertIsNone(db.execute("SELECT 1 FROM device_locations").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM learn_clients").fetchone())
            self.assertNotIn("host", devices.with_hosts(db, ("work", "b"), [{"id":ids[0]}])[0])

        def hosts():
            with self.s.db() as db:
                return [row["host"] for row in devices.with_hosts(db, who, [{"id":i} for i in ids])]

        self.assertEqual(hosts()[0]["id"], hosts()[1]["id"])
        self.assertEqual(hosts()[0]["prior_count"], 1)
        self.assertEqual(self.http.post("/v1/search",headers=self.api,json={}).status_code,422)
        self.assertEqual([h["last_ok"] for h in hosts()], [0, 0])
        self.assertEqual(self.http.get("/v1/capabilities",headers=self.api).status_code,200)
        current, spare = hosts()
        self.assertEqual((current["origin"],current["harness"],current["transport"]),("declared","codex","HTTP"))
        self.assertGreater(current["last_ok"],0)
        self.assertEqual(spare["last_ok"],0)
        mcp = self.http.post("/mcp", headers={
            "Authorization": "Bearer " + second_key, "Accept": "application/json, text/event-stream",
        }, json=dict(jsonrpc="2.0", id=1, method="tools/list", params={}))
        self.assertEqual(mcp.status_code, 200)
        self.assertTrue(mcp.json()["result"]["tools"])
        self.assertEqual([h["transport"] for h in hosts()], ["HTTP", "MCP"])
        self.assertNotIn(self.private,str(hosts()))
        with self.s.db(True) as db:
            db.execute("DELETE FROM network_grants WHERE client_id=?", (ids[0],))
            self.assertEqual([r[0] for r in db.execute("SELECT client FROM device_labels")],[ids[1]])
            db.execute("DELETE FROM clients WHERE id=?", (ids[1],))
            self.assertFalse(db.execute("SELECT 1 FROM device_labels").fetchone())

    def test_two_headers_and_real_socket_boundaries(self):
        c = self.http
        self.assertEqual(c.get("/health").json(), {"status": "ok"})
        for path in (
            "/",
            "/v1/login",
            "/v1/studio/state",
            "/v1/studio/clients",
            "/app.js",
            "/docs",
            "/vault/secret",
            "/v1/studio/library",
            "/v1/memories/xyz",
        ):
            for auth in (self.api, {"X-API-Key": self.owner, "Host": "127.0.0.1:19741"}):
                self.assertEqual(c.get(path, headers=auth).status_code, 404)
        for key in (self.local, self.owner, "Z" * 48, ""):
            self.assertEqual(c.get("/v1/capabilities", headers={"X-API-Key": key}).status_code, 401)
        self.assertRaises(
            PermissionError, self.s.issue, "a", "work", "Denied", "studio", True, network=True
        )
        for header in (self.api, self.bearer):
            r = c.get("/v1/capabilities", headers=header)
            self.assertEqual(r.status_code, 200)
            self.assertTrue(r.json()["network"])
            self.assertEqual(r.headers["cache-control"], "no-store")
        self.assertEqual(
            c.get("/v1/capabilities", headers={**self.api, **self.bearer}).status_code, 401
        )
        self.assertEqual(c.get("/v1/capabilities", headers=list(self.api.items()) * 2).status_code, 401)
        self.assertEqual(c.get("/v1/capabilities?key=unsupported", headers=self.api).status_code, 400)
        self.assertEqual(
            c.get(
                "/v1/capabilities", headers={**self.api, "Origin": "https://elsewhere.example"}
            ).status_code,
            403,
        )
        hdr = {
            **self.api,
            "Host": "recall.example",
            "Origin": "https://recall.example",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-For": "203.0.113.45",
        }
        self.assertEqual(c.get("/v1/capabilities", headers=hdr).status_code, 200)
        self.peer = "203.0.113.1"
        self.assertEqual(
            c.get("/v1/capabilities", headers={**hdr, "X-Forwarded-For": "192.168.42.1"}).status_code,
            403,
        )
        self.addr = ("127.0.0.1", 19742)
        self.assertEqual(c.get("/v1/capabilities", headers=self.api).status_code, 403)

    def test_limited_manifest_and_rejections(self):
        c = self.http
        for path in ("/openapi.json", "/v1/manifest", "/v1/capabilities", "/mcp"):
            self.assertEqual(c.get(path).status_code, 401)
        schema = c.get("/openapi.json", headers=self.api)
        self.assertEqual(schema.status_code, 200)
        for disallowed in ("studio", "/login", "Ticket", "Refine", "Grant"):
            self.assertNotIn(disallowed, schema.text)
        self.assertEqual(
            set(schema.json()["components"]["securitySchemes"]), {"RecallBearer", "ApiKey"}
        )
        manifest = c.get("/v1/manifest", headers=self.api).json()
        for op in manifest["operations"].values():
            self.assertIn(op.split()[1], schema.json()["paths"])
        self.assertEqual(c.post("/v1/search", headers=self.bearer, content="not-json").status_code, 415)
        self.assertEqual(
            c.post("/v1/search", headers=self.bearer, json={"query": "x" * 65536}).status_code, 413
        )
        r = c.post("/v1/search", headers=self.api, json={"query": "simple", "stray": "never-echo-me"})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("never-echo-me", r.text)
        self.assertEqual(
            c.post("/v1/search", headers=self.api, json={"query": self.private}).status_code, 400
        )
        with patch.object(self.gateway.budget, "take", return_value=False):
            self.assertEqual(c.get("/v1/capabilities", headers=self.bearer).status_code, 429)

    def test_local_ask_boundary(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock
        from adapters.ask_api import LocalQuestion
        from assist import Assistant

        result = dict(answer="暂无依据", sources=[], steps=["核对范围"], needs_review=True)
        module = SimpleNamespace(Request=LocalQuestion, collect=Mock(return_value=result))
        question = {"query": "海岸进度"}
        with patch.dict(sys.modules, {"agent_ask": module}), patch.object(Assistant, "complete") as cloud:
            for key in (self.read, self.private, self.shared):
                response = self.http.post("/v1/ask", json=question, headers={"X-API-Key": key})
                self.assertEqual(response.json(), result)
                self.assertEqual(module.collect.call_args.args[1], self.s.auth(key, network=True))
            for key in (self.local, self.owner):
                response = self.http.post("/v1/ask", json=question, headers={"X-API-Key": key})
                self.assertEqual(response.status_code, 401)
            response = self.http.post("/v1/ask", json=dict(question, topic="海岸"),
                                      headers={"X-API-Key": self.shared})
            self.assertEqual(response.status_code, 403)
            for field in ("mode", "model", "user", "project", "scope", "url", "agent"):
                bad = self.http.post("/v1/ask", json=dict(question, **{field: "never-echo-me"}),
                                     headers=self.bearer)
                self.assertEqual(bad.status_code, 422)
                self.assertNotIn("never-echo-me", bad.text)
            self.assertEqual(module.collect.call_count, 3)
            cloud.assert_not_called()

    def test_scoped_read_write_revoke_and_no_backup_grants(self):
        c = self.http
        data = dict(title="海岸验收", body="周日试运行", event_id="offline-example")
        first = c.post("/v1/memories", json=data, headers=self.api)
        self.assertEqual(first.status_code, 200)
        record = first.json()
        self.assertEqual(record["scope"], "private")
        self.assertEqual(
            record["id"], c.post("/v1/memories", json=data, headers=self.bearer).json()["id"]
        )
        self.assertEqual(
            c.post("/v1/memories", json=dict(data, scope="shared"), headers=self.api).status_code, 403
        )
        self.assertEqual(
            c.post("/v1/memories", json=data, headers={"X-API-Key": self.read}).status_code, 403
        )
        for path in ("/v1/context", "/v1/search"):
            reply = c.post(path, json={"query": "海岸验收"}, headers={"X-API-Key": self.read})
            self.assertEqual(reply.json()["items"][0]["id"], record["id"])
        uri = "/v1/memories/" + record["id"]
        self.assertEqual(c.get(uri, headers={"X-API-Key": self.shared}).status_code, 404)
        self.assertEqual(c.get(uri, headers={"X-API-Key": self.read}).json()["id"], record["id"])
        self.assertEqual(
            c.post("/v1/library/search", headers=self.api, json={"query": "历史"}).json()["total"], 0
        )
        self.assertEqual(c.post("/v1/classify", headers=self.api, json=data).json()["scope"], "private")
        backup(self.s, self.home / "backup")
        restore(self.home / "backup", self.home / "recovered", Stub())
        restored = Store(self.home / "recovered", None)
        self.assertRaises(PermissionError, restored.auth, self.private, network=True)
        uid = self.s.auth(self.private)["id"]
        with self.s.db(True) as db:
            db.execute("delete from clients where id=?", (uid,))
            self.assertFalse(
                db.execute("select 1 from network_grants where client_id=?", (uid,)).fetchone()
            )
        self.assertEqual(c.get(uri, headers=self.api).status_code, 401)

    def test_grant_is_explicit_on_local_studio_only(self):
        self.addr = ("127.0.0.1", 19741)
        h = {"authorization": "Bearer " + self.owner, "host": "127.0.0.1:19741"}
        body = dict(client="diagnostic", access="read", private=True)
        c = self.http
        first = c.post("/v1/studio/clients", headers=h, json=body).json()["token"]
        second = c.post("/v1/studio/clients", headers=h, json={**body, "network": True}).json()["token"]
        self.assertEqual(self.s.auth(second, network=True)["access"], "read")
        self.assertRaises(PermissionError, self.s.auth, first, network=True)
        state = c.get("/v1/studio/state", headers=h).json()
        self.assertEqual(state["network_url"], self.net.url)
        self.assertNotIn(second, json.dumps(state))
        self.assertNotIn(first, json.dumps(state))

    @patch.dict("os.environ", RECALL_SSH_HOST="lab-host")
    def test_native_delivery_only_for_bound_http_key_and_no_auto_reissue(self):
        val = operator_key(self.vault, True)
        self.assertEqual(operator_key(self.vault), val)
        self.assertNotIn(val, (self.config / "http-client.json").read_bytes())
        self.assertNotIn(val, (self.vault.root / "data/recall.sqlite").read_bytes())
        actor = self.s.auth(val.decode(), network=True)
        self.assertFalse(actor["auto"])
        self.assertEqual(actor["access"], "write")
        self.assertEqual(actor["private"], 1)
        from subprocess import CompletedProcess

        with (
            patch(
                "subprocess.run",
                side_effect=[
                    CompletedProcess([], 0),
                    CompletedProcess([], 0, val),
                    CompletedProcess([], 0),
                ],
            ) as run,
            patch("builtins.print") as output,
        ):
            clipboard()
            self.assertNotIn(val.decode(), str(output.call_args_list))
            self.assertEqual(run.call_args.kwargs["input"], val)
            self.assertNotIn(val.decode(), str([c.args for c in run.call_args_list]))
        with self.s.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (actor["id"],))
        self.assertRaises(PermissionError, operator_key, self.vault, True)
        self.assertRaises(PermissionError, operator_key, self.vault)

    def test_config_does_not_allow_wildcard_or_public_networks(self):
        f = self.config / "http.json"

        def write(net):
            f.write_text(json.dumps(dict(interface="en1", port=19742, clients=[net])))
            f.chmod(0o600)

        write("0.0.0.0/0")
        self.assertRaises(ValueError, Network.load, f)
        write("192.168.87.0/24")
        with patch("subprocess.check_output", return_value="192.168.87.34\n"):
            self.assertEqual(Network.load(f).address, "192.168.87.34")
        with patch("subprocess.check_output", return_value="0.0.0.0\n"):
            self.assertRaises(ValueError, Network.load, f)
        f.chmod(0o644)
        self.assertRaises(PermissionError, Network.load, f)

    def test_sdk_private_http_opt_in(self):
        from adapters import Recall
        from connect import provision

        path = self.config / "recall.json"

        def config(url, key=None, **extra):
            path.write_text(json.dumps(dict(url=url, token=key or self.private, **extra)))
            path.chmod(0o600)
            return path

        self.assertRaises(ValueError, Recall, config(self.net.url))
        for base in (
            "http://192.169.0.1",
            "http://192.168.9.9.example",
            "http://169.254.0.4",
            "http://172.32.0.1",
            "http://10.0.0.1?x=1",
            "http://10.0.0.1@host.example",
        ):
            self.assertRaises(ValueError, Recall, config(base, allow_private_http=True))
        self.assertRaises(ValueError, Recall, config(self.net.url, self.local, allow_private_http=True))
        self.assertFalse(Recall(config("https://api.example.test")).private_http)
        self.assertTrue(Recall(config(self.net.url, allow_private_http=True)).private_http)
        out = provision(self.home / "external", path, "mcp")
        self.assertTrue(Recall(out / "recall.json").private_http)

    @patch.dict("os.environ", RECALL_SSH_HOST="lab-host")
    def test_native_cancellation_and_failure_never_touch_clipboard(self):
        from subprocess import CompletedProcess

        with (
            patch("subprocess.run", return_value=CompletedProcess([], 1)) as run,
            patch("builtins.print"),
        ):
            clipboard()
            self.assertEqual(run.call_count, 1)
        with patch(
            "subprocess.run",
            side_effect=[CompletedProcess([], 0), CompletedProcess([], 0, b"unexpected")],
        ) as run:
            self.assertRaises(ValueError, clipboard)
            self.assertEqual(run.call_count, 2)

    def test_rate_windows_are_bounded(self):
        from http_api import Budget

        limit = Budget()
        with patch("http_api.monotonic", return_value=12):
            self.assertTrue(limit.take("a", 1))
            self.assertFalse(limit.take("a", 1))
            self.assertTrue(limit.take("b", 1))
        with patch("http_api.monotonic", return_value=72):
            self.assertTrue(limit.take("a", 1))
            for i in range(2100):
                limit.take(i, 1)
            self.assertEqual(len(limit.windows), 2048)
