import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from dossier_export import ReadOnlyStore, export, verify
from memory import Store


class ExportTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.root = Path(box.name)
        self.home = self.root / "data"
        self.store = Store(self.home, None)
        self.out = self.root / "archive"
        self.config = self.root / "client.json"
        self.key = self.store.issue("owner", "workspace", "writer", "write", True)
        self.configure(self.key)
        self.item = {
            "id": "f" * 32,
            "title": "../../nested",
            "body": "正文\n<script>1</script>",
            "kind": "event",
            "owner": "owner",
            "client": "writer",
            "scope": "private",
            "status": "active",
            "revision": 1,
            "created": "test",
            "updated": "test",
            "record": {
                "topic": "青枫",
                "stage": "tested",
                "branch": "dev/demo",
                "certainty": "reported",
                "evidence": "测试通过",
                "token": self.key,
            },
            "origin": "hidden",
            "token": self.key,
            "related": ["secret-id"],
        }
        self.core = Mock()
        self.core.current.return_value = {"version": 1, "items": [self.item]}
        self.start = patch.dict(sys.modules, dossier=self.core)
        self.start.start()
        self.addCleanup(self.start.stop)

    def configure(self, token):
        self.config.write_text(json.dumps({"token": token}))
        self.config.chmod(0o600)

    def save(self):
        return export(self.home, self.config, self.out)

    def test_scoped_verify(self):
        info = self.save()
        self.assertEqual(info["count"], 1)
        self.assertEqual(info, verify(self.out, info["manifest_sha256"]))
        with self.assertRaises(ValueError):
            verify(self.out, "0" * 64)
        actor = self.core.current.call_args.args[1]
        self.assertEqual((actor["user"], actor["project"]), ("owner", "workspace"))
        self.assertEqual(self.out.stat().st_mode & 0o077, 0)
        for file in self.out.iterdir():
            self.assertEqual(file.stat().st_mode & 0o077, 0)
            for forbidden in (self.key, "hidden", "secret-id"):
                self.assertNotIn(forbidden, file.read_text())
        md = self.out / (self.item["id"] + ".md")
        self.assertIn("测试通过", md.read_text())
        self.assertIn("\n    <script>", md.read_text())
        with self.assertRaises(FileExistsError):
            self.save()
        md.write_text("broken")
        with self.assertRaises(ValueError):
            verify(self.out)

    def test_reject_extra_files_and_links(self):
        self.save()
        extra = self.out / "extra"
        extra.write_text("abc")
        with self.assertRaises(ValueError):
            verify(self.out)
        extra.unlink()
        path = self.out / "manifest.json"
        path.rename(self.root / "manifest")
        path.symlink_to(self.root / "manifest")
        with self.assertRaises(ValueError):
            verify(self.out)

    def test_denied(self):
        self.config.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.save()
        for token in ("revoked", self.store.issue("reader", "workspace", "reader")):
            self.configure(token)
            with self.assertRaises(PermissionError):
                self.save()
        self.assertFalse(self.out.exists())
        self.core.current.assert_not_called()
        with ReadOnlyStore(self.home).db() as db, self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM clients")

    def test_forbidden_data(self):
        for field, value in (
            ("owner", "other"),
            ("status", "draft"),
            ("scope", "shared"),
            ("body", self.key),
        ):
            with (
                patch.dict(self.item, {field: value}),
                self.assertRaises((PermissionError, ValueError)),
            ):
                self.save()
        self.assertFalse(self.out.exists())
        self.item["id"] = "../danger"
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse((self.root / "danger.md").exists())
        self.assertFalse((self.out / "manifest.json").exists())

    def test_empty_archive(self):
        self.core.current.return_value["items"] = []
        self.assertEqual(self.save()["count"], 0)
        path = self.out / "dossier.json"
        path.write_text(path.read_text().replace("workspace", "alt"))
        with self.assertRaises(ValueError):
            verify(self.out)


class LocalExportIntegration(unittest.TestCase):
    def test_cli_exports_only_current_authorized_records(self):
        import subprocess

        from test_store import Stub

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Store(root / "db", Stub())
            for user, project in (("A", "alpha"), ("B", "alpha"), ("A", "beta")):
                author = store.auth(store.issue(user, project, "Studio", "studio", True))
                for status in ("active", "draft", "archived"):
                    store.save(
                        author,
                        {
                            "title": status,
                            "body": user + project,
                            "status": status,
                            "record": {"topic": "青枫", "stage": "tested", "evidence": "run-42"},
                        },
                    )
                original = store.save(
                    author, {"title": "已变更", "body": "旧版", "record": {"topic": "昨日"}}
                )
                store.save(
                    author,
                    {"id": original["id"], "revision": 1, "title": "已变更", "body": "普通笔记"},
                )
            key = store.issue("A", "alpha", "Reader", "read", True)
            config = root / "recall.json"
            config.write_text(json.dumps({"token": key}))
            config.chmod(0o600)
            out = root / "backup"
            cmd = [
                sys.executable,
                "-B",
                str(Path(__file__).resolve().parents[1] / "dossier_export.py"),
            ]
            result = subprocess.check_output(
                [*cmd, "export", "--home", store.root, "--config", config, "--out", out]
            )
            self.assertEqual(json.loads(result)["count"], 1)
            self.assertEqual(
                subprocess.check_output(
                    [*cmd, "verify", out, "--sha256", json.loads(result)["manifest_sha256"]]
                ),
                result,
            )
            data = json.loads((out / "dossier.json").read_text())
            self.assertEqual([r["body"] for r in data["items"]], ["Aalpha"])
            self.assertEqual(data["items"][0]["record"]["evidence"], "run-42")
