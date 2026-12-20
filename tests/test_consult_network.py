"""Two loopback listeners, real gateway, MCP, keeper and queue. Only model replies are synthetic."""

from concurrent.futures import ThreadPoolExecutor
from ipaddress import IPv4Network
from pathlib import Path
import json
import os
import socket
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

import httpx
import uvicorn

from adapters import Recall
from adapters.recall import ask
from assist import Assistant
from http_api import Network, NetworkAPI
from memory import Store
from recall import app_for
from test_agent import until
from test_project_draft import HostLab
import test_agent_pipeline as pipeline


class NetworkConsult(unittest.TestCase):
    def setUp(self):
        self.home = root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(root, pipeline.Encoder())
        studio = self.store.issue("A", "space", "Studio", "studio", True)
        self.token = self.store.issue("A", "space", "Bridge", "read", True, network=True)
        self.uid = self.store.auth(self.token)["id"]
        self.store.save(self.store.auth(studio), dict(title="样本复核", body=pipeline.TEXT))
        self.model = self.enterContext(patch.object(pipeline.models, "complete",
                                                   return_value=pipeline.reply("flash")))
        sockets = [self.enterContext(socket.socket()) for _ in range(2)]
        for sock in sockets:
            sock.bind(("127.0.0.1", 0))
        local, remote = (s.getsockname()[1] for s in sockets)
        net = Network("127.0.0.1", remote, (IPv4Network("127.0.0.0/8"),))
        with patch.object(Assistant, "config", return_value=None):
            app = app_for(self.store, local, net, agent_providers=pipeline.PROVIDERS)
        self.origins = []

        @app.middleware("http")
        async def observe(request, call_next):
            scope = request.scope
            if scope["path"] in ("/mcp", "/v1/consult"):
                self.origins.append((scope["path"], scope["server"], scope["client"],
                                     scope.get("recall_network"), scope["recall_actor"]["id"]))
            return await call_next(request)

        server = uvicorn.Server(uvicorn.Config(NetworkAPI(app, self.store, local, net),
                                log_level="error", access_log=False, proxy_headers=False))
        thread = Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(setattr, server, "should_exit", True)
        until(lambda: server.started)
        self.studio = self.enterContext(httpx.Client(base_url=f"http://127.0.0.1:{local}",
            headers={"Authorization": "Bearer " + studio}, trust_env=False))
        self.remote = self.enterContext(httpx.Client(base_url=net.url, trust_env=False,
            headers={"X-API-Key": self.token, "Accept": "application/json, text/event-stream"}))
        self.desk("automation", enabled=False, cloud=True)

    def desk(self, op, **fields):
        response = self.studio.post("/v1/studio/caretaker", json=dict(op=op, **fields))
        response.raise_for_status()
        return response.json()

    def rpc(self, consent=True, opt=True):
        args = dict(query="样本复核", depth="smart")
        if consent is not None:
            args["consent"] = consent
        return self.remote.post("/mcp", headers={"X-Recall-Consult": "1"} if opt else {},
            json=dict(jsonrpc="2.0", id=1, method="tools/call",
                      params=dict(name=ask.CONSULT, arguments=args)))

    def test_binding_consent_scope_and_expiry(self):
        self.assertIn("unauthorized", self.rpc().text)
        self.desk("client.grant", id=self.uid, enabled=True)
        for consent, opt in ((None, True), (1, True), ("true", True), (False, True), (True, False)):
            self.assertTrue(self.rpc(consent, opt).json()["result"]["isError"])
        self.model.assert_not_called()
        self.origins.clear()
        answer = self.rpc().json()["result"]["structuredContent"]
        self.assertIn("[1]", answer["answer"])
        outer, inner = self.origins
        self.assertEqual((outer[0], inner[0]), ("/mcp", "/v1/consult"))
        self.assertEqual(outer[1:], inner[1:])
        self.assertEqual(inner[-2:], (True, self.uid))
        self.desk("client.grant", id=self.uid, enabled=False)
        self.assertIn("unauthorized", self.rpc().text)
        self.assertEqual(self.remote.post("/v1/consult", json=dict(query="样本复核")).status_code, 403)
        self.desk("client.grant", id=self.uid, enabled=True)
        with self.store.db(True) as db:
            db.execute("UPDATE clients SET expires=? WHERE id=?", (time.time()-1, self.uid))
        self.assertEqual(self.rpc().status_code, 401)
        self.assertEqual(self.model.call_count, 1)

    def revoke_in_flight(self, network, transport="mcp"):
        self.desk("client.grant", id=self.uid, enabled=True)
        entered, release = Event(), Event()

        def wait(*args):
            entered.set()
            release.wait(4)
            return pipeline.reply("flash")

        self.model.side_effect = wait
        with ThreadPoolExecutor() as pool:
            if transport == "rest":
                future = pool.submit(self.remote.post, "/v1/consult",
                                     json=dict(query="样本复核", depth="smart"))
            elif transport == "sdk":
                path = self.home / "sdk.json"
                path.write_text(json.dumps(dict(url=str(self.remote.base_url), token=self.token,
                                                allow_consult=True)))
                path.chmod(0o600)
                future = pool.submit(Recall(path).consult, "样本复核", depth="smart", consent=True)
            else:
                future = pool.submit(self.rpc)
            try:
                self.assertTrue(entered.wait(3))
                if network:
                    with self.store.db(True) as db:
                        db.execute("DELETE FROM network_grants WHERE client_id=?", (self.uid,))
                else:
                    self.desk("client.grant", id=self.uid, enabled=False)
            finally:
                release.set()
            if transport == "rest":
                response = future.result(timeout=5)
                self.assertIn(response.status_code, (401, 403))
                self.assertNotIn("sources", response.json())
                self.assertNotIn("answer", response.json())
                self.assertNotIn("每周五", response.text)
                self.assertEqual(self.model.call_count, 1)
                return
            if transport == "sdk":
                with self.assertRaisesRegex(ask.AskError, "^unauthorized$"):
                    future.result(timeout=5)
                self.assertEqual(self.model.call_count, 1)
                return
            result = future.result(timeout=5).json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("unauthorized", str(result))
        self.assertNotIn("每周五", str(result))
        self.assertEqual(self.model.call_count, 1)

    def test_network_revocation_in_flight(self):
        self.revoke_in_flight(True)
        self.assertEqual(self.rpc().status_code, 401)

    def test_sdk_revocation_in_flight(self):
        self.revoke_in_flight(True, transport="sdk")

    def test_rest_network_revocation_in_flight(self):
        self.revoke_in_flight(True, transport="rest")
        response = self.remote.post("/v1/consult", json=dict(query="样本复核", depth="smart"))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.model.call_count, 1)

    def test_cloud_revocation_in_flight(self):
        self.revoke_in_flight(False)

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed hosts")
    def test_installed_network(self):
        self.desk("client.grant", id=self.uid, enabled=True)
        self.config = self.home / "fixture.json"
        self.config.write_text(json.dumps(dict(url=str(self.remote.base_url), token=self.token,
                                               allow_consult=True)))
        self.config.chmod(0o600)
        HostLab.run_hosts(self, lambda host: dict(query="样本复核", consent=True, depth="smart"))
        self.assertEqual(self.model.call_count, 2)
        self.assertTrue(all(entry[-2:] == (True, self.uid) for entry in self.origins))
        self.assertEqual([entry[0] for entry in self.origins], ["/v1/consult"] * 2)

    def test_timeout(self):
        self.desk("client.grant", id=self.uid, enabled=True)
        with patch("keeper.WAIT_SECONDS", 0):
            result = self.rpc().json()["result"]
        self.assertTrue(result["isError"])
        self.assertIn("consult_timeout", str(result))
        self.assertNotIn("样本复核", str(result))


class ClientErrors(unittest.TestCase):
    def test_error_codes(self):
        for status, code in ((409, "consult_stale"), (429, "rate_limited"), (504, "consult_timeout")):
            self.assertEqual(str(ask.consult_error(status)), code)
        for exc in (TimeoutError("hidden"), URLError(TimeoutError("hidden"))):
            with patch("adapters.recall.client.Recall") as client:
                client.allow_consult = True
                client.capabilities.return_value = dict(private=True, access="read")
                client.request.side_effect = exc
                with self.assertRaisesRegex(ask.AskError, "^consult_timeout$"):
                    ask.consult(client, dict(query="样本复核", consent=True))
                client.request.assert_called_once()
