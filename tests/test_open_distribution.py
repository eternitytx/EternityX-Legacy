"""No connection, account, Keychain entry, clipboard or runtime data needed."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import deploy_config as config
import package_release as release
import preview
from mac import build_private_kit, draft_receipts


class Distribution(unittest.TestCase):
    def test_ssh_and_invitation_fail_before_any_external_process(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(preview, "HOST", ""), \
                patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                preview.remote("123abcd", "start")
            with self.assertRaises(ValueError):
                preview.tunnel("stop")
            with self.assertRaises(ValueError):
                draft_receipts.remote("--wanted", {})
            with self.assertRaises(build_private_kit.SetupError):
                build_private_kit.bundle(None, None)
            run.assert_not_called()

    def test_only_bare_https_origins_and_plain_host_aliases(self):
        origin = "https://studio.example.invalid:8443"
        self.assertEqual(config.studio_origin(origin), origin)
        for value in ("", origin + "/", origin + "#login", origin + "?a=b", "http://example.invalid",
                      "https://user@example.invalid", "https://example.invalid:65536",
                      "https://example.invalid:0", "https://example.invalid\n", "https://.invalid"):
            self.assertRaises(ValueError, config.studio_origin, value)
        self.assertEqual(config.ssh_host("lab-host"), "lab-host")
        for value in ("", "host name", "a\nb", "-oOption=1", "$(echo bad)", "host;false"):
            self.assertRaises(ValueError, config.ssh_host, value)

    def test_remote_profile_is_quoted_and_isolated_even_with_spaces(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "Lab '$host' $(echo unquoted)"
            (profile / "Recall").mkdir(parents=True)
            with patch.dict(os.environ, {"RECALL_REMOTE_PROFILE": str(profile)}):
                command = config.remote_setup() + 'printf "%s" "$RECALL_FILE_GUARD"'
                actual = subprocess.check_output(["/bin/sh", "-c", command], text=True)
                self.assertEqual(actual, str(profile / ".recall-keys/reject"))
            with patch.dict(os.environ, {}, clear=True):
                self.assertIn("Library/Application Support/Recall Beta", config.remote_setup())
            for value in ("", "../profile", "/", "/tmp/../profile"):
                with patch.dict(os.environ, {"RECALL_REMOTE_PROFILE": value}):
                    self.assertRaises(ValueError, config.remote_setup)

    def test_only_reviewed_brand_art_is_packaged(self):
        for name in release.BRAND_ART:
            data = (release.ROOT / name).read_bytes()
            release.source_content(name, data)
            self.assertRaises(ValueError, release.source_content, name, data + b"unreviewed")
        for name in ("docs/personal.png", "docs/other.svg", "studio/other.png"):
            self.assertRaises(ValueError, release.source_path, name)

    def test_no_data_in_release_even_if_staged(self):
        for name in ("keys.env", "logs/trace.md", "mac/identity.json", "mac/Recall.key",
                     "data/recall.sqlite", "tests/credentials/key.py", "docs/.env",
                     "studio/node_modules/client.js", "vault/value.recallkey", "setup.dmg"):
            self.assertRaises(ValueError, release.source_path, name)
        for name in release.REQUIRED:
            release.source_path(name)
        self.assertTrue(release.SECRET.search(b"rka_" + b"a" * 44))
        with patch.object(subprocess, "check_output", return_value=b"120000 blob abc\treadme.py\0"):
            self.assertRaises(ValueError, release.tracked, "head")

    @unittest.skipUnless(Path("/bin/zsh").exists(), "macOS shell")
    def test_shortcuts_refuse_unconfigured_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "deploy_config.py").write_bytes(Path(config.__file__).read_bytes())
            for mode in release.SHORTCUTS.values():
                script = folder / mode
                script.write_text(release.shortcut(mode, "123abcd"))
                result = subprocess.run(["/bin/zsh", "-f", script], env={"HOME": tmp},
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("RECALL_", result.stderr)

    def test_extracted_source_check_does_not_need_git(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in release.REQUIRED:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if name in release.BRAND_ART:
                path.write_bytes((release.ROOT / name).read_bytes())
            else:
                path.write_text("synthetic\n")
        self.assertEqual(release.check_source(root), len(release.REQUIRED))
        unsafe = root / "docs/private.md"
        unsafe.write_text("rka_" + "1" * 44)
        self.assertRaises(ValueError, release.check_source, root)
        unsafe.unlink()
        unsafe.symlink_to(root / "README.md")
        self.assertRaises(ValueError, release.check_source, root)
        unsafe.unlink()
        (root / "README.md").unlink()
        self.assertRaises(ValueError, release.check_source, root)
