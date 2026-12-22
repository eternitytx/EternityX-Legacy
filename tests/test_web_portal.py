"""An isolated proxy, TLS origin and operator. Never contacts production."""

import json
import secrets
import unicodedata
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from http_api import Network, NetworkAPI
from memory import Store, digest
from recall import app_for
from test_store import Stub
from vault import Vault
from web_access import (
    FILE,
    provision,
    revoke_sessions,
    signature_message,
    save_password,
    verify_password,
    AlreadySet,
)
from web_portal import COOKIE, MAX_AGE, SETUP_COOKIE


class WebTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        home = Path(d.name)
        self.vault = Vault(home, initialize=True)
        cfg = self.vault.root / "config"
        cfg.mkdir(mode=0o700)
        self.cfg = cfg
        self.origin = "https://recall.example.test:888"
        self.peer = "192.168.87.11"
        self.settings = dict(
            interface="en1",
            port=19742,
            clients=["192.168.87.0/24"],
            studio=dict(origin=self.origin, proxy=self.peer),
        )
        self.config("http.json", self.settings)
        self.config("studio.json", {"user": "owner", "project": "One"})
        self.store = Store(self.vault.root / "data", Stub())
        self.local = self.store.issue("owner", "One", "Studio", "studio", True)
        self.ticket = self.store.issue("owner", "One", "Studio", "ticket", True, False, 120)
        self.api = self.store.issue("owner", "One", "HTTP", "write", True, network=True)
        self.key = provision(self.vault, True).decode()
        self.password = "  不同设备之间共享的私人空间 café! " + secrets.token_hex(4) + " "
        self.form = {"password": self.password, "confirm": self.password}
        self.network = self.load()
        self.server = (self.network.address, 19742)
        self.app = NetworkAPI(app_for(self.store, 19742, self.network), self.store, 19742, self.network)

        async def remote(scope, receive, send):
            if scope["type"] == "http":
                scope.update(server=self.server, client=(self.peer, 12112), scheme="http")
            return await self.app(scope, receive, send)

        self.http = TestClient(remote, base_url=self.origin, follow_redirects=False)
        self.http.__enter__()
        self.addCleanup(self.http.__exit__, None, None, None)
        self.headers = {
            "Origin": self.origin,
            "X-Recall-Studio": "1",
            "Sec-Fetch-Site": "same-origin",
            "X-Forwarded-Proto": "https",
        }

    def load(self):
        with patch("subprocess.check_output", return_value="192.168.87.168\n"):
            return Network.load(self.cfg / "http.json")

    def config(self, name, record):
        p = self.cfg / name
        p.write_text(json.dumps(record))
        p.chmod(0o600)

    def signed(self, *, stamp=None, origin=None):
        nonce = secrets.token_hex(16)
        stamp = int(time.time()) if stamp is None else stamp
        signer = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(self.key[4:]))
        signed = signer.sign(signature_message(origin or self.origin, stamp, nonce))
        return {"time": stamp, "nonce": nonce, "signature": signed.hex()}

    def post(self, route, data):
        return self.http.post("/studio/" + route, headers=self.headers, json=data)

    def mode(self):
        return self.http.get("/studio/status", headers=self.headers).json()["mode"]

    def code(self):
        issued = self.post("setup-code", self.signed())
        self.assertEqual(issued.status_code, 200)
        self.assertRegex(issued.json()["code"], r"^[0-9]{12}$")
        return issued.json()["code"]

    def pair(self):
        code = self.code()
        response = self.post("verify-setup", {"code": code})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.mode(), "setup")
        return response

    def login(self):
        self.pair()
        r = self.post("setup", self.form)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(self.password, r.text)
        self.assertNotIn(self.key, r.text)
        self.assertEqual(set(r.json()), {"session"})
        self.headers["X-Recall-Session"] = r.json()["session"]
        return r

    def test_native_chatgpt_bridge_and_download(self):
        url="/studio/chatgpt-bridge"
        proof={"proof":"x"*43,"port":17751}
        self.assertEqual(self.http.post(url,json=proof,headers=self.headers).status_code,403)
        self.assertEqual(self.http.post(url,json=proof).status_code,400)
        with patch("chatgpt_login.bridge",return_value=dict(received=True)):
            self.assertEqual(self.http.post(url,json=proof).json(),{"received":True})
        kit="/studio/chatgpt-helper"
        self.assertEqual(self.http.get(kit,headers=self.headers).status_code,401)
        self.login()
        self.assertEqual(self.http.post(url,json=proof).status_code,403)
        self.assertEqual(self.http.get(kit,headers=self.headers).status_code,404)
        target=self.vault.root/"bin"/"RecallLogin.zip"
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(b"synthetic")
        self.assertEqual(self.http.get(kit,headers=self.headers).content,b"synthetic")

    def test_named_signin(self):
        self.login()
        for login in ({}, {"user": ""}, {"user": " "}, {"user": "another"}):
            self.assertEqual(self.post("login", dict(login, password=self.password)).status_code, 401)
        self.assertEqual(self.post("login", {"user": "owner", "password": self.password}).status_code, 200)

    def test_public_connection_guide(self):
        reply = self.http.get("/connect.md", headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(reply.status_code, 200)
        self.assertIn(self.origin + "/mcp", reply.text)
        self.assertIn("--remote", reply.text)
        self.assertNotIn("rka_", reply.text)
        self.assertNotIn("set-cookie", reply.headers)
        self.assertEqual(self.http.get("/connect.md?test=1").status_code, 404)
        self.assertEqual(self.http.head("/connect.md").headers["content-length"], str(len(reply.content)))

    def test_personal_device_kit(self):
        self.assertEqual(self.post("devices", dict(op="list")).status_code, 401)
        self.login()
        pending = self.post("devices", dict(op="pair_start")).json()
        self.assertIn(self.origin + "/connect.md", pending["prompt"])
        self.assertEqual(self.post("devices", dict(op="pair_cancel", pair=pending["pair"])).json()["status"],
                         "cancelled")
        issued = self.post("devices", dict(op="create")).json()
        self.assertEqual(json.loads(issued["config"])["url"], self.origin)
        auth = {"Authorization": "Bearer " + issued["token"]}
        self.assertEqual(self.http.get("/v1/device-kit.zip", headers=auth).status_code, 200)
        listing = self.post("devices", dict(op="list"))
        self.assertTrue(issued["token"] not in listing.text)
        self.assertEqual(listing.json()["devices"][0]["id"], issued["id"])

    def test_context_preview_requires_owner_session_and_unexpired_reader(self):
        owner = self.store.auth(self.local)
        reader = self.store.auth(self.store.issue("owner", "One", "C", "read", True, network=True))
        self.store.save(owner, dict(title="值日分工", body="值日分工"))
        self.assertEqual(len(self.store.context(reader, "值日分工")["items"]), 1)
        call = self.store.state(owner)["calls"][0]
        path = "/studio/context-preview/" + call["id"]
        self.assertEqual(self.http.get(path, headers=self.headers).status_code, 401)
        self.assertEqual(self.http.get("/v1" + path, headers={"X-API-Key": self.api}).status_code, 404)
        self.login()
        self.assertEqual(self.http.get(path, headers=self.headers).json()["items"][0]["content"], "值日分工")
        with self.store.db(True) as db:
            db.execute("DELETE FROM network_grants WHERE client_id=?", (reader["id"],))
        self.assertEqual(self.http.get(path, headers=self.headers).json(), {"status": "unavailable", "items": []})

    def test_network_writer_context_requires_owner_preview_and_rechecks_network_scope(self):
        owner = self.store.auth(self.local)
        self.store.save(owner, dict(title="会场联络", body="会场联络"))
        key = {"X-API-Key": self.api}
        response = self.http.post("/v1/context", headers=key, json={"query": "会场联络", "limit": 4})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["items"]), 1)
        call = self.store.state(owner)["calls"][0]
        path = "/studio/context-preview/" + call["id"]
        self.assertEqual(self.http.get(path, headers=self.headers).status_code, 401)
        self.assertEqual(self.http.get("/v1" + path, headers=key).status_code, 404)
        self.login()
        reply = self.http.get(path, headers=self.headers).json()
        self.assertEqual(reply["client_access"], "write")
        self.assertEqual(reply["items"][0]["content"], "会场联络")
        uid = self.store.auth(self.api)["id"]
        with self.store.db(True) as db:
            db.execute("DELETE FROM network_grants WHERE client_id=?", (uid,))
        self.assertEqual(self.http.get(path, headers=self.headers).json(), {"status": "unavailable", "items": []})

    def test_personal_dossier_session_and_api(self):
        self.assertEqual(self.http.get("/studio/dossier", headers=self.headers).status_code, 401)
        self.login()
        data = dict(title="进度", body="已提交", record=dict(topic="青枫",stage="implemented",evidence="commit A"))
        self.assertEqual(self.post("memories", data).status_code, 200)
        items = self.http.get("/studio/dossier", headers=self.headers).json()["items"]
        self.assertEqual(items[0]["record"]["stage"], "implemented")
        self.assertEqual(self.http.get("/v1/dossier").status_code, 401)
        private = self.http.get("/v1/dossier", headers={"X-API-Key":self.api})
        self.assertEqual(private.json()["items"][0]["record"], items[0]["record"])

    def test_no_unverified_first_visitor_or_api_can_take_ownership(self):
        self.assertEqual(self.mode(), "verify")
        old_key = "rks_" + secrets.token_urlsafe(33)
        old_session = self.store.issue(
            "owner", "One", "Studio Web 1234567890abcdef", "studio", True, False, 999
        )
        self.http.cookies.set(COOKIE, old_session)
        self.assertEqual(self.http.get("/studio/state", headers=self.headers).status_code, 401)
        for item in [self.password, self.api, old_key, self.key, self.local]:
            self.assertEqual(self.post("login", {"user": "owner", "password": item}).status_code, 401)
            self.assertEqual(self.post("login", {"key": item}).status_code, 401)
        for item in [
            self.form,
            {},
            {"code": self.api},
            self.form | {"key": old_key},
            self.form | {"code": self.code()},
        ]:
            self.assertEqual(self.post("setup", item).status_code, 401)
        self.assertEqual(self.mode(), "verify")
        self.assertEqual(self.http.get("/studio/state", headers=self.headers).status_code, 401)
        self.assertEqual(self.http.get("/studio/status").status_code, 403)
        for path in ("status", "setup-code", "setup", "verify-setup"):
            self.assertEqual(
                self.http.post(
                    "/v1/studio/" + path, headers={"X-API-Key": self.api}, json={}
                ).status_code,
                404,
            )
        self.assertEqual(
            self.http.post(
                "/studio/setup", headers=self.headers | {"X-API-Key": self.api}, json=self.form
            ).status_code,
            401,
        )
        self.assertEqual(
            self.http.post(
                "/studio/setup", headers=self.headers | {"Origin": "https://other.test"}, json=self.form
            ).status_code,
            403,
        )
        self.assertEqual(
            self.http.post(
                "/studio/setup-code",
                headers=self.headers | {"X-Recall-Studio": "no"},
                json=self.signed(),
            ).status_code,
            403,
        )
        self.peer = "192.168.87.19"
        self.assertEqual(self.post("setup-code", self.signed()).status_code, 404)

    def test_signed_challenge_single_use_scope_and_expiry(self):
        for item in [
            self.signed(stamp=1),
            self.signed(stamp=int(time.time()) + 120),
            self.signed(origin="https://elsewhere.test"),
            self.signed() | {"signature": "0" * 128},
            {},
            [],
            None,
        ]:
            result = self.post("setup-code", item)
            self.assertIn(result.status_code, (401, 415))
            self.assertNotIn("code", result.json())
        signed = self.signed()
        code = self.post("setup-code", signed).json()["code"]
        self.assertEqual(self.post("setup-code", signed).status_code, 401)
        latest = self.code()
        self.assertEqual(self.post("verify-setup", {"code": code}).status_code, 401)
        res = self.post("verify-setup", {"code": latest})
        self.assertEqual(res.status_code, 200)
        self.assertNotIn(latest, res.text)
        for attr in ("httponly", "secure", "samesite=strict", "path=/", "max-age=600"):
            self.assertIn(attr, res.headers["set-cookie"].lower())
        proof = self.http.cookies.get(SETUP_COOKIE)
        self.assertNotIn(proof, repr(self.network))
        self.assertEqual(self.post("verify-setup", {"code": latest}).status_code, 401)
        self.assertEqual(self.http.get("/studio/state", headers=self.headers).status_code, 401)
        self.assertEqual(
            self.http.get("/v1/capabilities", headers={"Authorization": "Bearer " + proof}).status_code,
            401,
        )
        codes = self.network.web.enrollment
        code = self.code()
        with patch("web_access.time.monotonic", return_value=time.monotonic() + 601):
            self.assertFalse(codes.permitted(proof))
            self.assertRaises(PermissionError, codes.claim, code)
        self.assertEqual(self.mode(), "verify")
        self.assertEqual(self.post("setup", self.form).status_code, 401)
        self.pair()
        self.assertEqual(self.post("cancel-setup", {}).status_code, 200)
        self.assertIsNone(self.http.cookies.get(SETUP_COOKIE))
        self.assertEqual(self.post("setup", self.form).status_code, 401)

    def test_login_password_is_independent_of_vault_contents(self):
        from web_access import PasswordRule, checked_password
        import file_guard

        sample = secrets.token_hex(10)
        with patch("file_guard.configured", return_value=(b"x"*32, {
            len(sample): {file_guard.fingerprint(b"x"*32, sample.encode())}
        })):
            self.assertTrue(file_guard.known(sample))
            self.assertEqual(checked_password(sample, sample), sample)
            with self.assertRaises(PasswordRule):
                checked_password(self.api, self.api)

    def test_short_numeric_password_and_long_recovery_are_not_truncated(self):
        self.pair()
        short = "7"
        self.assertEqual(self.post("setup", {"password": short, "confirm": short}).status_code, 200)
        self.http.cookies.clear()
        self.assertEqual(self.post("login", {"user": "owner", "password": short}).status_code, 200)
        longer = "保留全部输入，不截断尾部！" * 100 + "甲"
        access = self.network.web
        save_password(self.vault.root, access.state(), longer, longer, recovery=True)
        self.assertEqual(self.post("login", {"user": "owner", "password": longer[:-1] + "乙"}).status_code, 401)
        self.assertEqual(self.post("login", {"user": "owner", "password": longer}).status_code, 200)
        self.assertEqual(self.post("login", {"user": "owner", "password": short}).status_code, 401)

    def test_long_first_password_and_short_local_reset(self):
        self.pair()
        long = "界" * 1500 + " end"
        self.assertEqual(self.post("setup", {"password": long, "confirm": long}).status_code, 200)
        self.http.cookies.clear()
        self.assertEqual(self.post("login", {"user": "owner", "password": long}).status_code, 200)
        save_password(self.vault.root, self.network.web.state(), "0234", "0234", recovery=True)
        self.assertEqual(self.post("login", {"user": "owner", "password": "0234"}).status_code, 200)
        self.assertEqual(self.post("login", {"user": "owner", "password": "234"}).status_code, 401)

    def test_password_first_run_only_and_restart(self):
        self.pair()
        p = self.cfg / FILE
        before = p.read_bytes()
        for val in [
            "",
            " " * 30,
            "123456789012345",
            self.api,
            self.key,
            "rks_" + secrets.token_urlsafe(33),
            "password123456789",
            "abc" * 9,
            "abcdef\n" * 5,
            None,
        ]:
            resp = self.post("setup", dict(password=val, confirm=val))
            self.assertEqual(resp.status_code, 422)
        self.assertEqual(self.post("setup", self.form | {"confirm": "mismatch"}).status_code, 422)
        self.assertEqual(p.read_bytes(), before)
        result = self.post("setup", self.form)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.mode(), "login")
        self.assertIsNone(self.http.cookies.get(SETUP_COOKIE))
        stored = p.read_bytes()
        self.assertNotIn(self.password.encode(), stored)
        self.assertNotIn(self.key.encode(), stored)
        self.assertNotIn(
            self.password.encode(), (self.vault.root / "data" / "recall.sqlite").read_bytes()
        )
        self.assertEqual(p.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(json.loads(stored)), {"identity", "scheme", "salt", "digest"})
        self.assertRaises(AlreadySet, provision, self.vault, True)
        self.assertEqual(self.post("setup", self.form).status_code, 409)
        self.assertEqual(self.post("setup-code", self.signed()).status_code, 409)
        self.assertEqual(self.post("verify-setup", {"code": "123456789012"}).status_code, 409)
        self.assertEqual(p.read_bytes(), stored)
        self.http.cookies.clear()
        self.assertEqual(self.post("login", {"user": "owner", "password": self.password.strip()}).status_code, 401)
        self.assertEqual(self.post("login", {"key": self.key}).status_code, 401)
        self.assertEqual(self.post("login", {"user": "owner", "password": self.api}).status_code, 401)
        logged = self.post("login", {"user": "owner", "password": unicodedata.normalize("NFD", self.password)})
        self.assertEqual(logged.status_code, 200)
        restored = self.load().web
        self.assertEqual(
            restored.authenticate(self.store, self.http.cookies.get(COOKIE))["project"], "One"
        )
        self.assertRaises(PermissionError, verify_password, restored.state(), self.password[1:])
        self.assertFalse(restored.enrollment.codes)
        self.assertNotIn(self.password, repr(restored))

    def test_corruption_never_reopens_setup_and_failed_write_is_retryable(self):
        self.pair()
        path = self.cfg / FILE
        original = path.read_bytes()
        with patch("web_access.os.replace", side_effect=OSError()):
            self.assertEqual(self.post("setup", self.form).status_code, 503)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.mode(), "setup")
        self.assertFalse(list(self.cfg.glob(".password-pending-*")))
        path.write_bytes(b"{}")
        self.assertRaises(PermissionError, self.load)
        self.assertNotEqual(self.http.get("/studio/status", headers=self.headers).status_code, 200)
        path.unlink()
        self.assertRaises(FileNotFoundError, self.load)
        self.assertEqual(self.http.get("/studio/status", headers=self.headers).status_code, 503)
        self.assertFalse(path.exists())

    def test_atomic_first_writer_and_recovery(self):
        record = self.network.web.state()
        first = save_password(self.vault.root, record, self.password, self.password)
        other = secrets.token_urlsafe(24)
        self.assertRaises(AlreadySet, save_password, self.vault.root, record, other, other)
        self.assertEqual(self.post("login", {"user": "owner", "password": self.password}).status_code, 200)
        cookie = self.http.cookies.get(COOKIE)
        new = save_password(self.vault.root, first, other, other, recovery=True)
        self.assertRaises(PermissionError, self.network.web.authenticate, self.store, cookie)
        self.assertEqual(self.http.get("/studio/session", headers=self.headers).status_code, 401)
        self.assertEqual(self.post("login", {"user": "owner", "password": self.password}).status_code, 401)
        self.assertEqual(self.post("login", {"user": "owner", "password": other}).status_code, 200)
        self.assertNotEqual(first["salt"], new["salt"])
        self.assertEqual(self.store.auth(self.api, network=True)["access"], "write")
        self.assertEqual(self.store.auth(self.local)["access"], "studio")

    def test_signin_rate_limit_does_not_block_api(self):
        for _ in range(15):
            self.assertEqual(self.post("verify-setup", {"code": "012345678901"}).status_code, 401)
        self.assertEqual(self.post("verify-setup", {"code": "012345678901"}).status_code, 429)
        self.assertEqual(
            self.http.get("/v1/capabilities", headers={"X-API-Key": self.api}).status_code, 200
        )
        self.assertEqual(self.mode(), "verify")

    def test_content_addressed_assets_only(self):
        import hashlib
        import re
        from web_portal import STATIC
        doc = self.http.get("/")
        assets = re.findall(r'"(/studio/assets/[a-f0-9]{64}/[a-z]+[.](?:js|css|png))"', doc.text)
        self.assertEqual({url.split("/")[-1] for url in assets}, set(STATIC.values()) - {"index.html"})
        self.assertEqual(doc.text.count('rel="apple-touch-icon"'), 2)
        self.assertEqual(doc.headers["cache-control"], "no-store")
        for url in assets:
            reply = self.http.get(url)
            self.assertEqual(reply.status_code, 200)
            if url.endswith(".png"):
                self.assertEqual(reply.headers["content-type"], "image/png")
                self.assertTrue(reply.content.startswith(b"\x89PNG"))
            self.assertEqual(hashlib.sha256(reply.content).hexdigest(), url.split("/")[-2])
            self.assertIn("immutable", reply.headers["cache-control"])
            self.assertIn("private", reply.headers["cache-control"])
            self.assertEqual(reply.headers["content-security-policy"], doc.headers["content-security-policy"])
        head = self.http.head(assets[-1])
        self.assertEqual(head.content, b"")
        self.assertEqual(int(head.headers["content-length"]), len(reply.content))
        for path in (assets[0] + "?q=1", assets[0] + ".js", "/studio/assets/unknown/index.html"):
            self.assertEqual(self.http.get(path).status_code, 404)

    def test_static_files_only_from_exact_trusted_origin(self):
        for path in ("/", "/app.js", "/app.css", "/base.css"):
            r = self.http.get(path)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.headers["cache-control"], "no-store")
            self.assertIn("script-src 'self';", r.headers["content-security-policy"])
            self.assertNotIn(self.key, r.text)
        self.assertIn("EternityX Studio", self.http.get("/").text)
        for path in (
            "/v1/login",
            "/vault",
            "/studio/state?key=abc",
            "/config/studio.json",
            "/studio/access",
            "/web_access.py",
            "/studio/%73tate",
        ):
            self.assertEqual(self.http.get(path, headers=self.headers).status_code, 404)
        for bad in (
            {"Host": "other.example.test:888"},
            {"Host": "192.168.87.168:19742"},
            {"Host": "recall.example.test"},
            {"X-Forwarded-Proto": "http"},
        ):
            self.assertEqual(self.http.get("/", headers=bad).status_code, 404)
        self.peer = "192.168.87.59"
        self.assertEqual(
            self.http.get("/", headers={"X-Forwarded-For": "192.168.87.11"}).status_code, 404
        )
        self.assertEqual(
            self.http.get("/v1/capabilities", headers={"X-API-Key": self.api}).status_code, 200
        )
        self.assertEqual(
            self.http.post("/studio/login", json={"key": self.key}, headers=self.headers).status_code,
            404,
        )

    def test_operator_enrollment_and_disabled_by_default(self):
        self.assertEqual(self.key, provision(self.vault, True).decode())
        self.assertNotIn(self.key, (self.cfg / FILE).read_text())
        self.assertNotIn(self.key.encode(), (self.vault.root / "data" / "recall.sqlite").read_bytes())
        self.assertNotIn(self.key, repr(self.network))
        for bad in (
            dict(proxy="0.0.0.0"),
            dict(proxy="192.168.1.8"),
            dict(origin="http://example.test"),
            dict(origin="https://example.test/"),
            dict(origin="https://*.example.test"),
        ):
            self.config("http.json", self.settings | {"studio": self.settings["studio"] | bad})
            with self.assertRaises(ValueError):
                self.load()
        del self.settings["studio"]
        self.config("http.json", self.settings)
        self.assertIsNone(self.load().web)
        self.config("studio.json", {"user": "owner", "project": "Other"})
        self.assertRaises(PermissionError, provision, self.vault)

    def test_cross_origin_replay_and_invalid_login_blocked(self):
        for override in (
            {"Origin": "https://evil.example.test:888"},
            {"Origin": "http://recall.example.test:888"},
            {"Sec-Fetch-Site": "same-site"},
            {"X-Recall-Studio": "no"},
        ):
            r = self.http.post("/studio/login", headers=self.headers | override, json={"key": self.key})
            self.assertEqual(r.status_code, 403)
        self.assertEqual(
            self.http.post(
                "/studio/login", headers={"X-Recall-Studio": "1"}, json={"key": self.key}
            ).status_code,
            403,
        )
        for key in ("", self.ticket, self.local, self.api, self.key + " ", None, 123, []):
            r = self.http.post("/studio/login", headers=self.headers, json={"key": key})
            self.assertEqual(r.status_code, 401)
            self.assertNotIn("set-cookie", r.headers)
        self.assertEqual(
            self.http.post(
                "/studio/login", headers=self.headers, json={"password": "x" * 65536}
            ).status_code,
            413,
        )
        self.assertEqual(
            self.http.post("/studio/login", headers=self.headers, content=self.key).status_code, 415
        )
        self.assertEqual(self.http.get("/studio/state", headers=self.headers).status_code, 401)

    def test_no_credential_crossover_logout_and_revocation(self):
        r = self.login()
        cookie = self.http.cookies.get(COOKIE)
        self.assertTrue(cookie and cookie != self.key)
        for attr in ("HttpOnly", "Secure", "samesite=strict", "path=/", "max-age="):
            self.assertIn(attr.lower(), r.headers["set-cookie"].lower())
        self.assertNotIn("domain=", r.headers["set-cookie"].lower())
        self.assertRaises(PermissionError, self.store.auth, cookie)
        self.assertEqual(self.http.get("/studio/state", headers=self.headers).status_code, 200)
        for path in ("/v1/capabilities", "/mcp", "/openapi.json"):
            self.assertEqual(self.http.get(path).status_code, 401)
            for key in [self.key, cookie, self.local]:
                self.assertEqual(self.http.get(path, headers={"X-API-Key": key}).status_code, 401)
        self.assertEqual(
            self.http.get("/studio/state", headers=self.headers | {"X-API-Key": self.api}).status_code,
            401,
        )
        self.assertEqual(
            self.http.get("/v1/studio/state", headers={"X-API-Key": self.api}).status_code, 404
        )
        self.assertEqual(
            self.http.get(
                "/studio/state", headers=self.headers | {"X-Recall-Session": "bad"}
            ).status_code,
            401,
        )
        self.assertEqual(
            self.http.get(
                "/studio/state", headers=self.headers | {"Origin": "https://other.example.test"}
            ).status_code,
            403,
        )
        r = self.http.post("/studio/logout", json={}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(self.http.cookies.get(COOKIE))
        self.assertEqual(
            self.http.get(
                "/studio/state", headers=self.headers | {"Cookie": COOKIE + "=" + cookie}
            ).status_code,
            401,
        )
        self.assertEqual(
            self.http.get(
                "/v1/capabilities", headers={"Authorization": "Bearer " + self.api}
            ).status_code,
            200,
        )
        for fake in (self.local, self.ticket, self.key, self.api):
            self.assertEqual(
                self.http.get(
                    "/studio/session", headers=self.headers | {"Cookie": COOKIE + "=" + fake}
                ).status_code,
                401,
            )

    def test_concurrent_setup_can_commit_only_one_password(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Lock
        from web_access import derive

        before = self.network.web.state()
        barrier = Barrier(2, timeout=12)
        active = Lock()

        def finish_together(*params):
            with active:
                value = derive(*params)
            barrier.wait()
            return value

        def submit(p):
            try:
                save_password(self.vault.root, before, p, p)
                return True
            except AlreadySet:
                return False

        passwords = [secrets.token_urlsafe(23), secrets.token_urlsafe(23)]
        with patch("web_access.derive", side_effect=finish_together), ThreadPoolExecutor(2) as pool:
            results = list(pool.map(submit, passwords))
        self.assertEqual(sum(results), 1)
        final = self.network.web.state()
        verify_password(final, passwords[results.index(True)])
        self.assertRaises(PermissionError, verify_password, final, passwords[results.index(False)])
        self.assertFalse(list(self.cfg.glob(".password-pending-*")))

    def test_normal_login_limits_confirmed_password_and_locks_after_setup(self):
        self.login()
        self.http.cookies.clear()
        for _ in range(15):
            self.assertEqual(self.post("login", {"user": "owner", "password": "bad"}).status_code, 401)
        self.assertEqual(self.post("login", {"user": "owner", "password": self.password}).status_code, 429)
        self.assertEqual(self.mode(), "login")
        self.assertEqual(
            self.http.get("/v1/capabilities", headers={"X-API-Key": self.api}).status_code, 200
        )

    def test_scoped_actions_switch_and_timeout(self):
        self.login()
        first = self.http.cookies.get(COOKIE)
        h0 = dict(self.headers)
        h = self.headers
        state = self.http.get("/studio/state", headers=h).json()
        self.assertEqual(state["network_url"], self.origin)
        self.assertEqual(state["project"], "One")
        self.assertNotIn(first, json.dumps(state))
        grant = {"client": "Reader", "network": False}
        self.assertEqual(self.http.post("/studio/clients", headers=h, json=grant).status_code, 403)
        key = self.http.post("/studio/clients", headers=h, json=grant | {"network": True}).json()[
            "token"
        ]
        self.assertEqual(self.store.auth(key, network=True)["access"], "read")
        uid = self.store.auth(key, network=True)["id"]
        self.assertTrue(self.http.delete("/studio/clients/" + uid, headers=h).json()["revoked"])
        self.assertRaises(PermissionError, self.store.auth, key, network=True)
        self.assertEqual(
            self.http.post(
                "/studio/memories", headers=h, json={"title": "测试", "body": "隔离示例"}
            ).status_code,
            200,
        )
        self.assertTrue(
            self.http.post("/studio/search", headers=h, json={"query": "隔离示例"}).json()["items"]
        )
        r = self.http.post("/studio/switch", headers=h, json={"project": "Two", "create": True})
        self.assertEqual(set(r.json()), {"session"})
        h["X-Recall-Session"] = r.json()["session"]
        cookie = self.http.cookies.get(COOKIE)
        self.assertNotEqual(first, cookie)
        self.assertEqual(self.http.get("/studio/state", headers=h0).status_code, 401)
        self.assertEqual(self.http.get("/studio/state", headers=h).json()["project"], "Two")
        self.assertRaises(PermissionError, self.network.web.authenticate, self.store, first)
        with self.store.db(True) as db:
            self.assertLessEqual(
                db.execute("select expires from clients where hash=?", (digest(cookie),)).fetchone()[0],
                time.time() + MAX_AGE,
            )
            db.execute("update clients set expires=1 where hash=?", (digest(cookie),))
        self.assertEqual(self.http.get("/studio/state", headers=h).status_code, 401)

    def test_operator_session_revocation_keeps_api_and_private_launcher(self):
        self.login()
        self.assertEqual(revoke_sessions(self.vault.root), 1)
        self.assertEqual(self.http.get("/studio/session", headers=self.headers).status_code, 401)
        self.assertEqual(self.store.auth(self.api, network=True)["access"], "write")
        self.assertEqual(self.store.auth(self.local)["access"], "studio")
        self.assertEqual(revoke_sessions(self.vault.root), 0)

    def test_forward_compatibility_same_port_distinct_bind_addresses(self):
        self.assertEqual(self.app.local, ("127.0.0.1", self.network.port))
        self.server = self.app.local
        legacy = {
            "Host": "127.0.0.1:19741",
            "Origin": "http://127.0.0.1:19741",
            "Authorization": "Bearer " + self.local,
        }
        self.assertEqual(self.http.get("/v1/studio/state", headers=legacy).status_code, 403)
        with patch.dict("os.environ", RECALL_FORWARD_PORT="19741"):
            self.assertEqual(self.http.get("/v1/studio/state", headers=legacy).status_code, 200)
            self.server = (self.network.address, self.network.port)
            self.assertEqual(self.http.get("/v1/studio/state", headers=legacy).status_code, 404)
            self.assertEqual(self.http.get("/", headers=legacy).status_code, 404)
