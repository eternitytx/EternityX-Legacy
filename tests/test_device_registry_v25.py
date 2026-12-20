"""Synthetic device bootstrap and revocation inside a real Store transaction."""
import hmac
import secrets
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import device_registry as devices
from memory import Store
from test_store import Stub


class DeviceRegistry(unittest.TestCase):
    def test_legacy_placements_and_device_keys_share_a_scoped_host_only(self):
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        who, other = ("sample", "one"), ("sample", "two")
        keys = [store.issue(u, "sample", "同名", "write", True) for u in ("one", "one", "one", "two")]
        ids = [store.auth(k)["id"] for k in keys]
        challenge = secrets.token_bytes(32)
        responses = [hmac.digest(bytes.fromhex(devices.digest(k)), challenge, "sha256") for k in keys]
        info = dict(installation="a"*32, computer="同名", program="Codex", channel="codex")
        with store.db(True) as db:
            db.executescript(devices.SCHEMA)
            db.execute("BEGIN IMMEDIATE")

            def put(i, scope, device):
                devices.locate_existing(db, scope, ids[i], device, challenge=challenge, response=responses[i])

            with self.assertRaises(PermissionError):
                devices.locate_existing(db, who, ids[1], info, challenge=challenge, response=responses[0])
            with self.assertRaises(PermissionError):
                put(3, who, info)
            put(0, who, info)
            put(1, who, dict(info, channel="hermes", program="Hermes"))
            put(2, who, dict(info, installation="b"*32))
            put(3, other, info)
            with self.assertRaises(ValueError):
                put(0, who, dict(info, installation="c"*32))
            for _ in range(2):
                root = devices.create(db, who)
                db.execute("UPDATE device_keys SET installation=? WHERE id=?",
                           (devices.digest(info["installation"]), root["id"]))
            clients = devices.with_hosts(db, who, [dict(id=i) for i in ids])
            self.assertNotIn("host", clients[3])
            host = clients[0]["host"]["id"]
            self.assertEqual(host, clients[1]["host"]["id"])
            self.assertNotEqual(host, clients[2]["host"]["id"])
            self.assertNotEqual(host, devices.with_hosts(db, other, [dict(id=ids[3])])[0]["host"]["id"])
            rows = devices.listing(db, who)
            self.assertEqual([r["host_id"] for r in rows], [host, host])
            for private in (info["installation"], devices.digest(info["installation"]), *keys):
                self.assertNotIn(private, str([clients, rows]))
            db.execute("DELETE FROM clients WHERE id=?", (ids[0],))
            db.execute("UPDATE clients SET hash=? WHERE id=?", (devices.digest("new"), ids[2]))
            self.assertEqual({r[0] for r in db.execute("SELECT client FROM device_locations")}, {ids[1], ids[3]})

    def test_device_lifecycle(self):
        store = Store(self.enterContext(tempfile.TemporaryDirectory()), Stub())
        who = ("sample", "one")
        other = ("sample", "two")
        enroll = Mock()
        self.enterContext(patch.dict(sys.modules, device_policy=SimpleNamespace(enroll=enroll, rotate=Mock())))
        with store.db(True) as db:
            db.executescript(devices.SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            db.executemany("INSERT INTO members VALUES(?,?,'member','')", (who, other))
            root = devices.create(db, who, "工作设备")
            spare = devices.create(db, other)
            self.assertTrue(devices.is_root(db, root["id"]))
            with self.assertRaises(PermissionError):
                devices.rotate(db, other, root["id"])
        def auth(item):
            return store.auth(item["token"], network=True, device="id" in item)
        info = dict(installation="a"*32, computer="Desk", system="Local", hardware="Mock",
                    program="Editor", profile="Editor", version="1", agent="Example", channel="codex")
        actor = auth(root)
        self.assertEqual((actor["access"], actor["private"]), ("read", 0))
        with store.db(True) as db:
            child = devices.connect(db, actor, root["token"], info)
            again = devices.connect(db, actor, root["token"], dict(info, version="2", agent="New"))
            self.assertEqual(child, again)
            self.assertRegex(child["learning_proof"], "^[a-f0-9]{64}$")
            enroll.assert_called_once_with(db, who, child["client"], info, child["learning_proof"])
            mcp = devices.connect(db, actor, root["token"], dict(info, channel="mcp"))
            self.assertNotEqual(mcp["token"], child["token"])
            self.assertEqual(mcp["learning_proof"], "")
            row, = devices.listing(db, who)
            self.assertEqual(len(row["clients"]), 2)
            self.assertIn("2", [c["version"] for c in row["clients"]])
            for value in (child["token"], child["learning_proof"], root["token"], info["installation"]):
                self.assertNotIn(value, str(row))
                self.assertNotIn(value, "".join(db.iterdump()))
            with self.assertRaises(PermissionError):
                devices.connect(db, actor, root["token"], dict(info, installation="b"*32))
            with self.assertRaises(ValueError):
                devices.connect(db, actor, root["token"], dict(info, user="two"))
        c = auth(child)
        self.assertEqual((c["user"], c["access"], c["private"], c["auto"]), ("one", "write", 1, 0))
        with store.db(True) as db:
            db.execute("DELETE FROM clients WHERE id=?", (mcp["client"],))
            with self.assertRaises(PermissionError):
                devices.connect(db, actor, root["token"], dict(info, channel="mcp"))
            rotated = devices.rotate(db, who, root["id"])
            with self.assertRaises(PermissionError):
                devices.connect(db, actor, root["token"], info)
        for item in (root, child, mcp):
            with self.assertRaises(PermissionError):
                auth(item)
        actor = auth(rotated)
        with store.db(True) as db:
            renewed = devices.connect(db, actor, rotated["token"], info)
            self.assertNotEqual(renewed["token"], child["token"])
            db.execute("DELETE FROM clients WHERE id=?", (rotated["id"],))
            self.assertFalse(devices.listing(db, who))
        with self.assertRaises(PermissionError):
            auth(renewed)
        actor = auth(spare)
        with store.db(True) as db:
            last = devices.connect(db, actor, spare["token"], info)
            db.execute("DELETE FROM members WHERE project=? AND user=?", other)
            self.assertFalse(devices.is_root(db, spare["id"]))
        for item in (spare, last):
            with self.assertRaises(PermissionError):
                auth(item)
