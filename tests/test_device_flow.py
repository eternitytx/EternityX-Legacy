"""A downloaded device kit, a real stdio process and the network API on loopback."""
from io import BytesIO
from ipaddress import IPv4Network
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from zipfile import ZipFile

from fastapi.testclient import TestClient
import httpx
import uvicorn

from http_api import Network, NetworkAPI
import learn_store
from memory import Store
from recall import app_for
from test_store import Stub


class DeviceFlow(unittest.TestCase):
    def test_install_and_revoke(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        store = Store(home / "db", Stub())
        def bearer(token):
            return {"Authorization": "Bearer " + token}
        owner, other = [bearer(store.issue(uid, "space", "Studio", "studio", True))
                        for uid in ("a", "b")]
        sock = self.enterContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        net = Network("127.0.0.1", port, (IPv4Network("127.0.0.0/8"),))
        app = app_for(store, port, net)
        local = TestClient(app)
        gateway = NetworkAPI(app, store, port + 1, net)
        # The network gateway rewrites Host to the trusted Studio port.
        gateway.host = net.url.split("//")[1].encode()
        server = uvicorn.Server(uvicorn.Config(gateway, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(setattr, server, "should_exit", True)
        for _ in range(250):
            if server.started:
                break
            time.sleep(.02)
        self.assertTrue(server.started)
        http = self.enterContext(httpx.Client(base_url=net.url, trust_env=False))

        def studio(op, headers=owner, **params):
            return local.post("/v1/studio/devices", headers=headers, json=dict(op=op, **params))

        created = studio("create")
        self.assertEqual(created.status_code, 200)
        root = created.json()
        auth = bearer(root["token"])
        self.assertEqual(json.loads(root["config"])["url"], net.url)
        self.assertEqual(studio("list", other).json()["devices"], [])
        self.assertEqual(studio("rotate", other, id=root["id"]).status_code, 403)
        self.assertEqual(http.get("/v1/capabilities", headers=auth).status_code, 401)
        self.assertEqual(http.post("/mcp", json={}, headers=auth).status_code, 401)
        kit = http.get("/v1/device-kit.zip", headers=auth)
        self.assertEqual(kit.status_code, 200)
        with ZipFile(BytesIO(kit.content)) as z:
            z.extractall(home / "kit")
        env = dict(HOME=str(home), PATH=os.defpath, PYTHONDONTWRITEBYTECODE="1")
        def run(argv, data):
            proc = subprocess.run(argv, cwd=home / "kit", input=data, text=True,
                                  env=env, capture_output=True, timeout=18)
            self.assertEqual(proc.returncode, 0, proc.stderr[:120])
            self.assertTrue(root["token"] not in proc.stdout + proc.stderr)
            return proc.stdout
        for channel in ("codex", "hermes", "mcp"):
            result = run([sys.executable, "device_setup.py", "--url", net.url, "--channel", channel,
                          "--program", channel, "--agent", "Assistant"], root["token"] + "\n")
            launch, = json.loads(result)["mcpServers"].values()
        work = home / "project"
        work.mkdir(mode=0o700)
        for channel in ("codex", "hermes"):
            args = [sys.executable, "device_setup.py", "--remote", "--url", net.url,
                    "--channel", channel, "--program", channel, "--agent", "Assistant"]
            if channel == "codex":
                args.extend(["--cwd", str(work)])
            receipt = json.loads(run(args, root["token"] + "\n"))
            self.assertTrue(receipt["verified"])
            folder = Path(receipt["home"])
            if channel == "codex":
                import tomllib
                cfg = tomllib.loads((folder / "config.toml").read_text())["mcp_servers"]["recall"]
                self.assertNotIn("command", cfg)
                self.assertTrue(Path(cfg["http_headers_helper"]).is_file())
                self.assertEqual(len(json.loads((folder / "hooks.json").read_text())["hooks"]), 3)
            else:
                cfg = json.loads((folder / "config.yaml").read_text())["mcp_servers"]["recall"]
                self.assertNotIn(root["token"], str(cfg))
                self.assertEqual(cfg["tools"]["include"], ["recall_capabilities", "recall_propose"])
            self.assertEqual(cfg["url"], net.url + "/mcp")
        rpc = [
            dict(id=1, method="initialize", params=dict(protocolVersion="2025-06-18",
                 capabilities={}, clientInfo=dict(name="Actual Editor", version="2.5"))),
            dict(method="notifications/initialized"),
            dict(id=2, method="tools/list", params={}),
        ]
        out = run([launch["command"], *launch["args"]],
                  "".join(json.dumps(dict(jsonrpc="2.0", **r))+"\n" for r in rpc))
        init, listing = map(json.loads, out.splitlines())
        self.assertIn("result", init)
        self.assertIn("recall_search", {t["name"] for t in listing["result"]["tools"]})
        devices = studio("list").json()["devices"]
        self.assertEqual(len(devices), 1)
        self.assertEqual(len(devices[0]["clients"]), 3)
        client, = [c for c in devices[0]["clients"] if c["channel"] == "mcp"]
        self.assertEqual((client["program"], client["agent"]), ("Actual Editor", "Assistant"))
        uid = (home / ".recall/device-id").read_text()
        path = "/v1/device/connect"
        fields = dict(installation=uid, channel="codex", program="codex", computer="Test")
        self.assertEqual(http.post(path, headers=auth, json=dict(fields, installation="0"*32)).status_code, 403)
        data = http.post(path, headers=auth, json=fields).json()
        child = bearer(data["token"])
        self.assertEqual(http.get("/v1/capabilities", headers=child).status_code, 200)
        self.assertEqual(http.get("/v1/device-kit.zip", headers=child).status_code, 401)
        with store.db(True) as db:
            learn_store.bind(db, ("space", "a"), data["client"], False, "codex", "Test")
        self.assertEqual(http.post(path, headers=auth, json=fields).json()["client"], data["client"])
        with store.db() as db:
            self.assertFalse(db.execute("SELECT enabled FROM learn_clients WHERE client=?",
                                        (data["client"],)).fetchone()[0])
        rotated = studio("rotate", id=root["id"]).json()
        self.assertEqual(http.get("/v1/capabilities", headers=child).status_code, 401)
        self.assertEqual(http.get("/v1/device-kit.zip", headers=auth).status_code, 401)
        renewed = http.post(path, headers=bearer(rotated["token"]), json=fields).json()
        self.assertEqual(renewed["client"], data["client"])
        self.assertTrue(renewed["learning_proof"] != data["learning_proof"])
        with store.db() as db:
            self.assertFalse(learn_store.active(db, ("space", "a"), renewed["client"]))
        run([sys.executable, "device_setup.py", "--url", net.url, "--channel", "codex",
             "--program", "codex"], rotated["token"] + "\n")
        self.assertEqual(studio("revoke", id=root["id"]).json()["devices"], [])
        self.assertEqual(http.get("/v1/capabilities", headers=bearer(renewed["token"])).status_code, 401)
        self.assertEqual(http.get("/v1/device-kit.zip", headers=bearer(rotated["token"])).status_code, 401)
