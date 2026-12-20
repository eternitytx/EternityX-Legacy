"""Synthetic transfer checks for the optional tables added with managed archives."""
from pathlib import Path
import tempfile
import unittest

from memory import Store
import snapshots
from test_store import Stub


class ArchiveTransfer(unittest.TestCase):
    def test_optional_authorities_are_not_portable(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = Store(root / "origin", Stub())
        names = ("managed_cadence", "managed_support", "filing_rules", "filing_links")
        with store.db() as db:
            for name in names:
                if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone():
                    # A fully integrated Store may have installed the actual schema.
                    self.assertIn(name, snapshots.OPTIONAL_AUTOMATION)
                    continue
                db.execute(f"CREATE TABLE {name}(ref TEXT)")
                db.execute(f"INSERT INTO {name} VALUES ('synthetic-reference')")
            with self.assertRaises(ValueError):
                db.execute("CREATE TABLE filing_future(ref TEXT)")
                snapshots._automation(db)
            db.execute("DROP TABLE filing_future")
        info = snapshots.backup(store, root / "copy")
        for name in names:
            self.assertEqual(info["counts"][name], 0)
        snapshots.export_json(store, root / "copy.json")
        self.assertNotIn("synthetic-reference", (root / "copy.json").read_text())
