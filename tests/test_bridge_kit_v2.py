"""Private kit packaging and late trust failure, with synthetic inputs only."""

import json
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import patch

from mac import build_private_kit as build
import test_private_kit as legacy


class PrivateBridgeKit(TestCase):
    @skipUnless(Path("/bin/zsh").exists(), "macOS kit launcher")
    def test_allowlist_loads_without_checkout_or_site_packages(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, image = base / "input", base / "image"
        source.mkdir(mode=0o700)
        image.mkdir(mode=0o700)
        for name, value in (("identity.json", json.dumps(legacy.META)), ("Recall.key", "rka_" + "0" * 44),
                            ("activation.code", secrets.token_hex(32)), ("unrelated", "extra")):
            build.atomic(source / name, value)
        build.bundle(source, image, "https://studio.example.invalid")
        guide = (image / "使用说明.md").read_text()
        self.assertIn("仅召回不附带 Git 分支", guide)
        tools = image / "工具"
        self.assertFalse((tools / "unrelated").exists())
        for name in build.FILES:
            self.assertEqual((tools / name).read_bytes(), (legacy.ROOT / name).read_bytes())
        command = ("import sys; sys.path.insert(0,sys.argv[1]); from adapters import codex_hook; "
                   "from adapters.recall import learning,activity,delivery; "
                   "assert delivery.decode_activity is activity.decode_activity")
        subprocess.run([sys.executable, "-IBS", "-c", command, str(tools)], cwd=source,
                       check=True, capture_output=True, timeout=5)

    def test_post_trust_failure_leaves_no_profile_activity_or_grant(self):
        lab = legacy.KitUpgrade()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        watched = [lab.codex / name for name in ("config.toml", "hooks.json", "AGENTS.md")]
        original = [path.read_bytes() for path in watched]

        def host(home, root, command, expected, *, trusted, verify_mcp=None):
            if not trusted:
                return [dict(eventName=event, key=key, currentHash="sha256:" + str(i) * 64, trustStatus="untrusted")
                        for i, (event, key) in enumerate(expected.items(), 1)]
            self.assertEqual((home / "config.toml").read_text().count("trusted_hash"), 3)
            self.assertFalse((lab.new / ".access.json.learning").exists())
            raise legacy.kit.SetupError("synthetic trust failure")

        with patch.object(legacy.kit, "verify_host", side_effect=host), self.assertRaisesRegex(
                legacy.kit.SetupError, "synthetic trust failure"):
            lab.install()
        self.assertTrue(original == [path.read_bytes() for path in watched])
        self.assertFalse(lab.new.exists())
        with lab.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM learn_installations").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM learn_invites").fetchone()[0], 1)

    def test_failed_second_write_restores_original_bytes_and_mode(self):
        setup = legacy.setup
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        path = home / "config.toml"
        setup.atomic(path, "# original\r\n", 0o644)
        tx = setup.Changes(home)
        tx.put(path, "# first\n", secret=True)
        replace = setup.os.replace
        before = set(home.iterdir())

        def fail(source, target):
            if target == path:
                raise OSError("synthetic write failure")
            return replace(source, target)

        with patch.object(setup.os, "replace", side_effect=fail), self.assertRaises(OSError):
            tx.put(path, "# second\n", secret=True)
        self.assertEqual(set(home.iterdir()), before)
        tx.rollback()
        self.assertEqual(path.read_bytes(), b"# original\r\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)

    def test_v3_moved_interpreter_old_activity_and_read_only_upgrade(self):
        lab = legacy.KitUpgrade()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        setup = legacy.setup
        with patch.object(legacy.kit, "verify_host", return_value=[]):
            lab.install(False)
        hooks = lab.codex / "hooks.json"
        current = setup.hook_command(lab.new)
        old = setup.hook_command(lab.new, "/old/python3")
        hooks.write_text(hooks.read_text().replace(current, old))
        self.assertIn(old, hooks.read_text())
        activity = lab.new / "adapters/recall/activity.py"
        activity.unlink()
        watched = [hooks, lab.codex / "config.toml", lab.codex / "AGENTS.md", lab.new / "access.json"]
        original = [p.read_bytes() for p in watched]
        with patch.object(legacy.kit, "verify_host", side_effect=legacy.kit.SetupError("late failure")):
            with self.assertRaisesRegex(legacy.kit.SetupError, "late failure"):
                lab.install()
        self.assertEqual(original, [p.read_bytes() for p in watched])
        self.assertFalse(activity.exists())
        with patch.object(legacy.kit, "verify_host", return_value=[]):
            backup = lab.install(False)
            self.assertIsNone(lab.install(False, check=True))
        self.assertIn(current, hooks.read_text())
        self.assertNotIn(old, hooks.read_text())
        self.assertIn("activity.py", (backup / "manifest.json").read_text())
        self.assertFalse(json.loads(watched[-1].read_text())["learning"])
        self.assertEqual(set(json.loads(hooks.read_text())["hooks"]), {"UserPromptSubmit"})
