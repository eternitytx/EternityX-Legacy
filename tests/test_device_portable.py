"""Synthetic device registrations and an offline installation prompt."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from device_guide import guide
import snapshots
from test_store import Store, Stub


class DevicePortable(unittest.TestCase):
    def test_private_guide_and_child_first_portable_copy(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Store(root / "live", Stub())
        key = store.issue("a", "lab", "Kit", "read", network=True)
        child = store.issue("a", "lab", "MCP", "read", network=True)
        base = "https://recall.example.invalid"
        output = guide(base, key)
        self.assertEqual(json.loads(output["config"]),
                         dict(url=base, key=key, channel="mcp", program="MCP", agent=""))
        self.assertEqual(output["prompt"].count(key), 1)
        self.assertIn("GET " + base + "/v1/device-kit.zip", output["prompt"])
        self.assertIn("stdin", output["prompt"])
        with self.assertRaises(ValueError):
            guide(base + "/v1", key)

        with store.db() as db:
            db.executescript("""
                DROP TABLE IF EXISTS device_clients;
                DROP TABLE IF EXISTS device_keys;
                CREATE TABLE device_keys(id TEXT PRIMARY KEY REFERENCES clients(id));
                CREATE TABLE device_clients(id TEXT REFERENCES clients(id), root TEXT REFERENCES device_keys(id),
                                            computer TEXT);
                CREATE TRIGGER child_first BEFORE DELETE ON device_keys
                  WHEN EXISTS(SELECT 1 FROM device_clients WHERE root=OLD.id)
                  BEGIN SELECT RAISE(ABORT,'device clients remain'); END;
                CREATE TRIGGER unregister AFTER DELETE ON device_clients BEGIN
                  DELETE FROM clients WHERE id=OLD.id;
                  INSERT INTO memory_revoked VALUES(OLD.id);
                END;
            """)
            db.execute("INSERT INTO device_keys SELECT id FROM clients WHERE client='Kit'")
            db.execute("""INSERT INTO device_clients SELECT id,(SELECT id FROM device_keys),'fixture-computer'
                          FROM clients WHERE client='MCP'""")
        info = snapshots.backup(store, root / "copy")
        for name in ("device_clients", "device_keys", "memory_revoked"):
            self.assertEqual(info["counts"][name], 0)
        snapshots.export_json(store, root / "transfer.json")
        self.assertNotIn("fixture-computer", (root / "transfer.json").read_text())
        self.assertEqual(store.auth(child)["user"], "a")
        file = root / "copy" / "recall.sqlite"
        with sqlite3.connect(file) as db:
            db.execute("INSERT INTO device_keys VALUES('tampered')")
        with self.assertRaisesRegex(ValueError, "设备"):
            snapshots.inspect(file)
