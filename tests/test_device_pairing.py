"""Synthetic Studio users, disposable device homes and a real network gateway on loopback."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
from ipaddress import IPv4Network
import json
import os
from pathlib import Path
import re
import select
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest import TestCase
from zipfile import ZipFile

from fastapi.testclient import TestClient
import httpx
import uvicorn

from http_api import Network, NetworkAPI
from memory import Store
from recall import app_for
from test_store import Stub


def bearer(token):
    return {"Authorization": "Bearer " + token}


class PairFlow(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.home / "db", Stub())
        self.owner, self.peer = [self.store.issue(uid, "space", "Studio", "studio", True) for uid in ("a", "b")]
        sock = self.enterContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        net = Network("127.0.0.1", port, (IPv4Network("127.0.0.0/8"),))
        self.app = app_for(self.store, port, net)
        self.local = TestClient(self.app)
        gateway = NetworkAPI(self.app, self.store, port + 1, net)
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
        self.http = self.enterContext(httpx.Client(base_url=net.url, trust_env=False))
        self.url = net.url
        self.info = dict(installation="c"*32, channel="codex", program="Codex")

    def studio(self, op, owner=None, **extra):
        return self.local.post("/v1/studio/devices", headers=bearer(owner or self.owner), json=dict(op=op, **extra))

    def start(self):
        response = self.studio("pair_start")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["expires_in"], 600)
        self.assertNotIn("token", data)
        self.ident = data["pair"]
        self.prompt = data["prompt"]
        return re.search(r"rka_once_[A-Za-z0-9_-]{39}", self.prompt)[0]

    def submit(self, code, **payload):
        return self.http.post("/v1/device/pair", headers=bearer(code), json=payload)

    def test_owner_atomicity_and_expiry(self):
        code = self.start()
        self.assertEqual(self.http.get("/v1/capabilities", headers=bearer(code)).status_code, 401)
        self.assertEqual(self.submit(code, **self.info, user="b").status_code, 400)
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: self.submit(code, **self.info), range(2)))
        self.assertEqual(sum(r.status_code == 200 for r in responses), 1)
        grant = next(r.json() for r in responses if r.status_code == 200)
        ticket, pin = grant["ticket"], grant["pin"]
        self.assertEqual(self.submit(ticket).json(), {"status": "waiting"})
        self.assertEqual(self.studio("pair_approve", self.peer, pair=self.ident, pin=pin).status_code, 403)
        self.assertEqual(self.studio("pair_status", pair=self.ident).json()["status"], "claimed")
        wrong = f"{(int(pin)+1)%1000000:06d}"
        self.assertEqual(self.studio("pair_approve", pair=self.ident, pin=wrong).status_code, 400)
        self.assertFalse(self.studio("list").json()["devices"])
        self.assertEqual(self.studio("pair_approve", pair=self.ident, pin=pin).status_code, 200)
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(self.submit, [ticket, ticket]))
        self.assertEqual(sum(r.status_code == 200 for r in result), 1)
        item = next(r.json() for r in result if r.status_code == 200)
        self.assertEqual((item["user"], item["project"]), ("a", "space"))
        self.assertEqual(len(self.studio("list").json()["devices"]), 1)
        self.assertFalse(self.studio("list", self.peer).json()["devices"])
        self.assertEqual(self.http.get("/v1/device-kit.zip", headers=bearer(item["token"])).status_code, 401)
        code = self.start()
        self.app.state.device_pairing.items[self.ident].deadline -= 601
        self.assertEqual(self.submit(code, **self.info).status_code, 401)
        code = self.start()
        self.assertEqual(self.studio("pair_cancel", pair=self.ident).status_code, 200)
        self.assertEqual(self.submit(code, **self.info).status_code, 401)
        grant = self.submit(self.start(), **self.info).json()
        self.studio("pair_approve", pair=self.ident, pin=grant["pin"]).raise_for_status()
        actor = self.store.auth(self.owner)
        with self.store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (actor["id"],))
        self.assertEqual(self.submit(grant["ticket"]).status_code, 403)

    def test_downloaded_installer(self):
        code = self.start()
        kit = self.http.get("/v1/device-kit.zip", headers=bearer(code))
        self.assertEqual(kit.status_code, 200)
        self.assertIn(sha256(kit.content).hexdigest(), self.prompt)
        with ZipFile(BytesIO(kit.content)) as archive:
            archive.extractall(self.home / "kit")
        work = self.home / "project"
        work.mkdir(mode=0o700)
        args = [sys.executable, "device_setup.py", "--pair", "--remote", "--url", self.url,
                "--program", "Codex", "--channel", "codex", "--cwd", str(work)]
        env = dict(HOME=str(self.home), PATH=os.defpath, PYTHONDONTWRITEBYTECODE="1")
        with subprocess.Popen(args, cwd=self.home/"kit", env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
            try:
                proc.stdin.write(code+"\n")
                proc.stdin.flush()
                self.assertTrue(select.select([proc.stderr], [], [], 12)[0])
                message = proc.stderr.readline()
                pin = re.search("[0-9]{6}", message)[0]
                self.studio("pair_approve", pair=self.ident, pin=pin).raise_for_status()
                out, err = proc.communicate(timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assertEqual(proc.returncode, 0)
            self.assertTrue(json.loads(out)["verified"])
            self.assertNotIn("rka_", message + out + err)
        folder, = (self.home/".recall/devices").iterdir()
        self.assertFalse((folder/"device.json").exists())
        self.assertNotIn(code, (folder/"access.json").read_text())
        self.assertTrue((self.home/".codex/hooks.json").is_file())
