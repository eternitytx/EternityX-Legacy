"""Isolated Store and new synthetic snapshots. No network, timers, or deletion."""
import hashlib
from pathlib import Path
import secrets
import tempfile
from unittest import TestCase

from memory import Store
import r11_backup
import portable_impact
from test_store import Stub


class Backups(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Store(self.base / "source", Stub())
        self.actor = self.store.auth(self.store.issue("甲", "a", "Studio", "studio", True))
        self.uid = self.store.save(self.actor, dict(title="合成蓝杉", body="初版资料"))["id"]
        self.key = secrets.token_bytes(32)
        self.control = self.base / "control"
        self.scratch = self.base / "scratch"
        self.control.mkdir(mode=0o700)
        self.scratch.mkdir(mode=0o700)
        self.repo = self.base / "chain"

    def plan(self, **options):
        return r11_backup.Backup(self.store, repo=self.repo, control=self.control,
                                 scratch=self.scratch, **options)

    def run_backup(self, run):
        return self.plan().run_once(key=self.key, run=run, keep=2, initialize=run == 1)

    def digests(self):
        return {(d.name, f.name): hashlib.sha256(f.read_bytes()).digest()
                for d in (self.store.root, self.control, self.repo) for f in d.iterdir() if f.is_file()}

    def test_selected_exports_and_space_failure(self):
        from unittest.mock import patch
        import snapshots
        with patch("storage_capacity.disk_status", side_effect=[dict(status="ok"), dict(status="insufficient")]):
            with self.assertRaises(ValueError):
                self.run_backup(1)
        self.assertFalse(self.repo.exists())
        self.run_backup(1)
        dest = self.base / "portable.json"
        digest = snapshots.export_json(self.store, dest)["sha256"]

        def review(expected):
            return portable_impact.exports(((dest, expected),), ("a", "甲"), self.uid, 1)

        before = self.digests()
        with self.assertRaises(ValueError):
            review("0" * 64)
        self.assertEqual(review(digest)["exact_copies"], 1)
        self.assertEqual(self.plan().manifest(key=self.key)["sequence"], 1)
        with patch("storage_capacity.disk_status", return_value=dict(status="insufficient")):
            with self.assertRaises(ValueError):
                self.run_backup(2)
        self.assertEqual(before, self.digests())
