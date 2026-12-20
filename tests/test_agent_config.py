"""No real credentials, default profiles or remote model calls."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import agent_config as config
from assist import Assistant
from vault import Vault


class AgentConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, RECALL_PROFILE=str(self.home)))
        self.path = self.home / "Recall/config/agent.json"
        self.fake = secrets.token_urlsafe(32)
        guard = patch("httpx.Client", side_effect=AssertionError("unexpected HTTP"))
        guard.start()
        self.addCleanup(guard.stop)

    def install(self, name, value=None):
        config.install(name, self.fake if value is None else value, base=self.home)

    def load(self):
        return config.load(self.home)

    def test_review_profile_keeps_standard_credentials_separate(self):
        self.install("astra")
        self.install("sota-gpt-isolated")
        self.assertEqual(set(self.load()),{"astra"})
        profiles = config.load(self.home,reviews=True)
        self.assertEqual(set(profiles),{"sota-gpt-isolated"})
        self.assertEqual(profiles["sota-gpt-isolated"].model,"gpt-isolated")
        self.assertNotEqual(profiles["sota-gpt-isolated"].key_path,self.load()["astra"].key_path)
        with self.assertRaises(ValueError):
            self.install("sota-gpt-unsafe/other")

    def test_generic_profile_routes_and_isolated_grants(self):
        for k in ("astra","flash","chat-vendor/small","responses-reason-v2"):
            self.install(k)
        profiles=config.load(self.home,reviews=True)
        self.assertEqual(set(profiles),{"chat-vendor/small","responses-reason-v2"})
        self.assertEqual(profiles["chat-vendor/small"].url,config.FLASH_URL)
        self.assertEqual(profiles["responses-reason-v2"].url,config.ASTRA_URL)
        self.assertEqual(len({m.key_path for m in {**profiles,**self.load()}.values()}),4)
        for name in ("chat-https://example","chat-../escape","responses-"+config.ASTRA_MODEL):
            with self.assertRaises(ValueError):
                self.install(name)

    def test_absent_and_independent(self):
        with patch.object(Path, "home", return_value=self.home):
            self.assertEqual(config.load(), {})
            self.assertEqual(list(self.home.iterdir()), [])
            config.install("Astra", self.fake.encode())
            agents = config.load()
            self.assertEqual(set(agents), {"astra"})
            self.assertIsInstance(agents["astra"], Assistant)
            self.assertEqual(agents["astra"].url, "https://api.openai.com/v1/responses")
            self.assertEqual(agents["astra"].model, "gpt-6.3-astra")
        self.install("Flash")
        both = self.load()
        self.assertEqual(both["astra"], agents["astra"])
        self.assertEqual(both["flash"].url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(both["flash"].model, "deepseek-chat")
        self.assertNotEqual(both["flash"].key_path, both["astra"].key_path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertNotIn("https:", self.path.read_text())
        v = Vault(self.home)
        for name, agent in both.items():
            self.assertRegex(agent.key_path, r"^recall-key://[0-9a-f]{32}$")
            self.assertEqual(v.model_headers(agent.key_path, agent.url, agent.model),
                             {"Authorization": "Bearer " + self.fake})
            for url, model in ((agent.url + "/other", agent.model), (agent.url, agent.model + "-other")):
                with self.assertRaises(PermissionError):
                    v.model_headers(agent.key_path, url, model)
        for file in self.home.rglob("*"):
            if file.is_file():
                self.assertNotIn(self.fake.encode(), file.read_bytes())

    def test_reinstall_rotation_is_scoped(self):
        v = Vault(self.home, initialize=True)
        other = v.seal("A", "project", self.fake.encode())
        v.model_binding(other, config.FLASH_URL, config.FLASH_MODEL, allow=True)
        self.install("flash")
        self.assertEqual(set(self.load()), {"flash"})
        self.install("astra")
        original = self.load()
        old = original["flash"]
        self.assertNotEqual(other, v.resolve(old.key_path))
        snapshot = self.path.read_bytes()
        self.install("flash")
        self.assertEqual(snapshot, self.path.read_bytes())
        self.install("flash", secrets.token_hex(32))
        now = self.load()
        self.assertNotEqual(now["flash"], old)
        self.assertEqual(now["astra"], original["astra"])
        with self.assertRaises(PermissionError):
            v.model_binding(old.key_path, old.url, old.model)
        v.model_binding(other, old.url, old.model)
        self.path.write_bytes(snapshot)
        with self.assertRaises(PermissionError):
            self.load()

    def test_tampered_config(self):
        self.install("astra")
        self.install("flash")
        pristine = self.path.read_bytes()
        for change in (
            lambda d: d.update(url="https://untrusted.invalid"),
            lambda d: d.update(version=True),
            lambda d: d["providers"].pop("astra"),
            lambda d: d["providers"].update(flash=d["providers"]["astra"]),
            lambda d: d["providers"].update(astra="/tmp/key"),
        ):
            data = json.loads(pristine)
            change(data)
            self.path.write_bytes(config.canonical(data) + b"\n")
            with self.assertRaises(PermissionError):
                self.load()
            with self.assertRaises(PermissionError):
                self.install("flash")
        self.path.write_bytes(pristine + b" ")
        with self.assertRaises(PermissionError):
            self.load()

    def test_tampered_ciphertext_or_grant(self):
        self.install("flash")
        agent = self.load()["flash"]
        v = Vault(self.home)
        key = v.resolve(agent.key_path)
        grant = v.private / (key.stem + ".model.allow")
        for file in (key, grant):
            data = file.read_bytes()
            file.write_bytes(b"corrupt")
            with self.assertRaises(PermissionError):
                self.load()
            file.write_bytes(data)
        grant.unlink()
        with self.assertRaises(PermissionError):
            self.load()

    def test_route_update_requires_explicit_reinstall(self):
        self.install("flash")
        old = self.load()["flash"]
        with patch.object(config, "FLASH_MODEL", "synthetic-replacement"):
            with self.assertRaises(PermissionError):
                self.load()
            self.install("flash")
            agent = self.load()["flash"]
            self.assertNotEqual(agent.key_path, old.key_path)
            self.assertEqual(agent.model, "synthetic-replacement")
            with self.assertRaises(PermissionError):
                Vault(self.home).model_binding(old.key_path, old.url, old.model)

    def test_private_paths(self):
        self.install("flash")
        self.path.chmod(0o644)
        with self.assertRaises(PermissionError):
            self.load()
        self.path.chmod(0o600)
        alias = self.home / "alias"
        alias.hardlink_to(self.path)
        with self.assertRaises(PermissionError):
            self.load()
        alias.unlink()
        for path in (self.path, self.path.parent, self.home / "Recall", self.home / ".recall-keys"):
            path.rename(alias)
            path.symlink_to(alias)
            with self.assertRaises(PermissionError):
                self.load()
            with self.assertRaises(OSError):
                self.install("astra")
            path.unlink()
            alias.rename(path)
        alias.symlink_to(self.home)
        with self.assertRaises(PermissionError):
            config.load(alias)

    def test_failed_write_keeps_previous_grant(self):
        self.install("flash")
        previous = self.load()
        data = self.path.read_bytes()
        before = set((self.home / ".recall-keys").glob("*.model.allow"))
        with patch("agent_config.os.replace", side_effect=OSError), self.assertRaises(OSError):
            self.install("flash", secrets.token_hex(24))
        self.assertEqual(data, self.path.read_bytes())
        self.assertEqual(self.load(), previous)
        self.assertEqual(set((self.home / ".recall-keys").glob("*.model.allow")), before)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_concurrent(self):
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(self.install, ["flash", "astra"] * 4))
        self.assertEqual(set(self.load()), {"flash", "astra"})
        self.assertEqual(len(list((self.home / "Recall/vault").glob("*.recallkey"))), 2)

    def test_invalid_and_no_command_line_secret(self):
        for bad in ("", b" ", "a\nb", b"x"*4097, "非ASCII", None, 9):
            with self.assertRaises(ValueError):
                config.install("flash", bad, base=self.home)
        with self.assertRaises(ValueError):
            self.install("other")
        for args in (["astra"], ["flash", "unexpected-argument"]):
            result = subprocess.run([sys.executable, "-B", config.__file__, *args],
                                    env=dict(os.environ, HOME=str(self.home)),
                                    input=self.fake.encode(), capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn(self.fake.encode(), result.stdout + result.stderr)
            self.assertNotIn(b"unexpected-argument", result.stderr)
        self.assertFalse(self.path.exists())

    def test_both_routes_change(self):
        self.install("astra")
        self.install("flash")
        with patch.object(config, "FLASH_MODEL", "new-flash"), patch.object(
            config, "ASTRA_MODEL", "new-astra"
        ):
            self.install("astra")
            with self.assertRaises(PermissionError):
                self.load()
            self.install("flash")
            self.assertEqual({a.model for a in self.load().values()}, {"new-flash", "new-astra"})

    def test_cli_hidden_prompt_only(self):
        with patch.object(Path, "home", return_value=self.home), patch.object(
            sys, "argv", ["agent_config.py", "flash"]
        ), patch.object(sys.stdin, "isatty", return_value=True), patch(
            "getpass.getpass", return_value=self.fake
        ) as hidden, patch("builtins.print") as output:
            config.main()
        hidden.assert_called_once()
        self.assertNotIn(self.fake, repr(output.call_args_list))
        self.assertEqual(set(self.load()), {"flash"})
