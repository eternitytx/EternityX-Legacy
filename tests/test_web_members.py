"""Only members with existing private credentials can open a personal login."""
import hmac
import secrets
import sqlite3
import unittest

from fastapi.testclient import TestClient

from memory import digest
import learn_store
import snapshots
import test_web_portal as fixture
from web_portal import COOKIE


class MemberAccess(unittest.TestCase):
    setUp = fixture.WebTests.setUp
    config = fixture.WebTests.config
    load = fixture.WebTests.load
    post = fixture.WebTests.post

    def test_existing_member_only(self):
        name, home = "member-a", "personal"
        user = self.store.issue(name, home, "Studio", "studio", True, ttl=7200)
        pw = secrets.token_hex(16)
        form = dict(password=pw, confirm=pw)
        self.assertEqual(self.post("member", dict(op="register", user=name, **form)).status_code, 401)
        self.assertEqual(self.post("login", dict(user=name, password=pw)).status_code, 401)
        local = TestClient(self.app.app)
        def activate(key):
            return local.post("/v1/studio/open-login", headers={"Authorization":"Bearer "+key}, json=form)

        self.assertEqual(activate(self.local).status_code, 403)
        self.assertEqual(activate(self.api).status_code, 403)
        result = activate(user)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(activate(user).status_code, 403)
        old = result.json()["recovery"]
        logged = self.post("login", dict(user=name, password=pw))
        self.assertEqual(logged.status_code, 200)
        self.headers["X-Recall-Session"] = logged.json()["session"]
        initial = self.http.cookies.get(COOKIE)
        self.assertEqual(self.post("devices",dict(op="create")).status_code, 200)
        self.assertEqual(self.post("switch",dict(project="One",create=False)).status_code, 403)
        changed = dict(op="recover", user=name, code=old, password=pw+"!", confirm=pw+"!")
        self.assertEqual(self.post("member",changed).status_code, 200)
        self.assertEqual(self.post("member",changed).status_code, 401)
        self.assertEqual(self.post("devices",dict(op="list")).status_code, 401)
        with self.assertRaises(PermissionError):
            self.network.web.authenticate(self.store,initial)
        self.assertEqual(self.post("login",dict(user=name,password=pw)).status_code,401)
        self.assertEqual(self.post("login",dict(user=name,password=pw+"!")).status_code,200)
        copy = self.cfg.parent / "portable"
        snapshots.backup(self.store,copy)
        with sqlite3.connect(copy / "recall.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM studio_accounts").fetchone()[0],0)

    def test_native_pairing_challenge(self):
        name, home = "member-b", "private"
        key = self.store.issue(name, home, "Native", "write", True, network=True)
        uid = self.store.auth(key)["id"]
        pw, proof = secrets.token_hex(16), secrets.token_hex(32)
        with self.store.db(True) as db:
            learn_store.bind(db,(home,name),uid,True,"hermes","Fixture")
            learn_store.pin(db,(home,name),uid,proof)
        def create():
            nonce = self.post("member",dict(op="challenge")).json()["nonce"]
            message = "\n".join(("Recall Studio member v1",self.origin,nonce,digest(key),digest(pw)))
            sig = hmac.digest(bytes.fromhex(digest(proof)),message.encode(),"sha256").hex()
            return dict(op="activate", password=pw, confirm=pw, fingerprint=digest(key),
                        nonce=nonce, kit="0"*64, paired=sig)
        payload = create()
        self.assertEqual(self.post("member",dict(payload,paired="0"*64)).status_code,401)
        self.assertEqual(self.post("member",payload).status_code,401)
        result = self.post("member",create())
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.json()["user"],name)
        self.assertEqual(self.post("member",create()).status_code,401)
