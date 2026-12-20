import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import dossier
import dossier_export as archive
from dossier_restore import restore
from memory import Store
from test_store import Stub


class Rehearsal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "archive"
        self.out = self.root / "trial"
        self.store = Store(self.root / "original", Stub())
        actor = self.store.auth(self.store.issue("A", "demo", "Studio", "studio", True))
        old = self.store.save(actor, dict(title="旧版", body="旧内容", record={"topic": "旧"}))
        self.store.save(actor, dict(
            id=old["id"], revision=1, title="青枫", body="第一行\n第二行", kind="event",
            record=dict(topic="青枫", stage="tested", branch="dev/demo",
                        evidence="run-42", certainty="confirmed"),
        ))
        self.store.save(actor, dict(title="第二条", body="自述", record={"topic": "提议"}))
        self.store.save(actor, dict(title="普通记忆", body="不在导出范围"))
        config = self.root / "config"
        self.key = self.store.issue("A", "demo", "Reader", "read", True)
        config.write_text(json.dumps({"token": self.key}))
        config.chmod(0o600)
        info = archive.export(self.store.root, config, self.src)
        self.pins = dict(sha256=info["manifest_sha256"], project="demo", owner="A")
        self.data = json.loads((self.src / "dossier.json").read_bytes())

    def test_cli_reopen(self):
        cmd = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "dossier_restore.py"),
               str(self.src), "--out", str(self.out), "--project", "demo", "--owner", "A"]
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertFalse(self.out.exists())
        info = json.loads(subprocess.check_output([*cmd, "--sha256", self.pins["sha256"]]))
        self.assertEqual(info, dict(count=2, downgraded=1, manifest_sha256=self.pins["sha256"]))
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        for file in self.out.iterdir():
            self.assertEqual(file.stat().st_mode & 0o077, 0)
            self.assertNotIn(self.key.encode(), file.read_bytes())
        db = Store(self.out, Stub())
        with self.assertRaises(PermissionError):
            db.auth(self.key)
        actor = dict(user="A", project="demo", private=True, access="read")
        expected = self.data["items"]
        for item in expected:
            item["record"]["certainty"] = "reported"
            item["related"] = []
        self.assertEqual(dossier.current(db, actor)["items"], expected)
        self.assertEqual(dossier.current(db, dict(actor, user="B"))["items"], [])
        with db.db() as conn:
            for table in ("members", "clients", "network_grants"):
                self.assertFalse(conn.execute(f"SELECT * FROM {table}").fetchall())
            rows = conn.execute("SELECT revision,record FROM revisions ORDER BY revision").fetchall()
            self.assertEqual([r[0] for r in rows], [1, 2])
            self.assertEqual(json.loads(rows[1][1])["body"], "第一行\n第二行")
        archive.verify(self.src, self.pins["sha256"])

    def reject(self, **pins):
        with self.assertRaises((OSError, ValueError)):
            restore(self.src, self.out, **(self.pins | pins))
        self.assertFalse(self.out.exists())

    def test_tamper(self):
        self.reject(sha256=None)
        self.reject(sha256="0" * 64)
        self.reject(owner="B")
        self.reject(project="other")
        extra = self.src / "extra"
        extra.touch()
        self.reject()
        extra.unlink()
        for file in list(self.src.iterdir()):
            content = file.read_bytes()
            file.write_bytes(content + b" ")
            self.reject()
            file.unlink()
            self.reject()
            outside = self.root / file.name
            outside.write_bytes(content)
            outside.chmod(0o600)
            file.symlink_to(outside)
            self.reject()
            file.unlink()
            file.hardlink_to(outside)
            self.reject()
            file.unlink()
            outside.rename(file)

    def test_resealed_invalid(self):
        # Even an internally consistent export with a matching pin must pass policy.
        item = self.data["items"][0]
        for obj, key, value in (
            (self.data, "version", True), (self.data, "owner", "B"),
            (self.data, "project", "other"), (item, "scope", "shared"),
            (item, "owner", "B"), (item, "status", "draft"), (item, "client", "../x"),
            (item, "revision", True), (item, "revision", 0), (item, "kind", "custom"),
            (item, "created", "yesterday"), (item, "body", self.key),
            (item, "body", "recall-key://test"), (item, "title", " "),
            (item, "origin", "private"), (item["record"], "extra", "no"),
            (item["record"], "certainty", "confirmed"), (item["record"], "stage", "tested"),
        ):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                hashes = {}
                for name, content in archive._files(self.data):
                    (self.src / name).write_bytes(content)
                    hashes[name] = archive._digest(content)
                manifest = archive._manifest(hashes)
                (self.src / "manifest.json").write_bytes(manifest)
                self.reject(sha256=archive._digest(manifest))
        for uid in ("../escape", self.data["items"][1]["id"]):
            item["id"] = uid
            (self.src / "dossier.json").write_bytes(archive._json(self.data))
            self.reject(sha256=archive._digest(manifest))

    def test_paths_and_existing_store(self):
        link = self.root / "alias"
        link.symlink_to(self.root)
        original = self.store.root / "recall.sqlite"
        before = original.read_bytes()
        empty = self.root / "empty"
        empty.mkdir()
        self.out.symlink_to(self.store.root)
        for src, target in (
            (link / "archive", self.root / "new"),
            (self.src, link / "new"), (self.src, self.out), (self.src, empty),
            (self.src, self.store.root), (self.src, self.store.root / "new"),
            (self.src, self.src / "new"), (self.src, empty / ".." / "new"),
        ):
            with self.subTest(target=target), self.assertRaises(OSError if ".." not in target.parts else ValueError):
                restore(src, target, **self.pins)
        self.assertEqual(original.read_bytes(), before)
        self.assertTrue(self.out.is_symlink())
        self.assertEqual(list(empty.iterdir()), [])
        self.assertFalse((self.root / "new").exists())

    def test_cleanup_after_write(self):
        with patch("dossier_restore._check", side_effect=sqlite3.DatabaseError), self.assertRaises(sqlite3.DatabaseError):
            restore(self.src, self.out, **self.pins)
        self.assertFalse(self.out.exists())
        self.assertEqual(restore(self.src, self.out, **self.pins)["count"], 2)

    def test_private_workspace_required(self):
        self.src.chmod(0o755)
        self.reject()
        self.src.chmod(0o700)
        file = self.src / "manifest.json"
        file.chmod(0o644)
        self.reject()
        file.chmod(0o600)
        parent = self.root / "public"
        parent.mkdir()
        parent.chmod(0o755)
        self.out = parent / "trial"
        self.reject()

    def test_empty_archive(self):
        config = self.root / "empty-config"
        key = self.store.issue("B", "demo", "Viewer", "read", True)
        config.write_text(json.dumps({"token": key}))
        config.chmod(0o600)
        src = self.root / "empty-export"
        pin = archive.export(self.store.root, config, src)["manifest_sha256"]
        info = restore(src, self.out, sha256=pin, project="demo", owner="B")
        self.assertEqual(info["count"], 0)
        with Store(self.out, None).db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM notes").fetchone()[0], 0)
