"""Exercise a synthetic V2 -> V3 upgrade. Real Codex is optional outside macOS."""
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import sys
import tempfile
import time
from unittest import TestCase, skipUnless
from unittest.mock import patch

from mac import install_private as kit
import codex_setup as setup
from memory import digest
from test_project_draft import HostLab

ROOT = Path(__file__).resolve().parents[1]
RULE = "## Recall 长期记忆\n\n旧版内容。\n"
META = dict(member="member", client="Test Desktop", project="lab", display="样例成员", probe="海蓝服务部署位置")
UNRELATED = "## 其他应用\n\n另一段无关配置\n"


class SetupLogic(TestCase):
    def test_initial_config_with_public_defaults_becomes_private_across_trust_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = home / "config.toml"
            setup.atomic(path, "# untouched\n", 0o644)
            tx = setup.Changes(home)
            value = kit.mcp(tx.get(path), "synthetic", "http://example.invalid")
            tx.put(path, value, secret=True)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            tx.put(path, value + "\n# reviewed\n", secret=True)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            tx.rollback()
            self.assertEqual(path.read_text(), "# untouched\n")
            self.assertEqual(path.stat().st_mode & 0o777, 0o644)
            setup.atomic(path, value, 0o644)
            with self.assertRaises(kit.SetupError):
                setup.Changes(home).put(path, value + "\n", secret=True)

    def test_preserve_unrelated_and_abort_ambiguous_hook_or_unreviewed_trust(self):
        before = "# Marker\n" + kit.OLDER + "\n" + RULE + UNRELATED
        after = kit.rules(before, META, True, RULE)
        self.assertTrue(after.startswith("# Marker\n"))
        self.assertTrue(after.endswith(UNRELATED))
        self.assertEqual(kit.rules(after, META, True, RULE), after)
        self.assertNotIn("旧版内容", after)
        self.assertNotIn("本人已同意", kit.rules(after, META, False, RULE))
        with self.assertRaises(kit.SetupError):
            kit.rules(before.replace("旧版内容", "自定义内容"), META, False, RULE)
        with self.assertRaises(kit.SetupError):
            kit.mcp('[mcp_servers.recall]\nurl="other"\n', "other", "http://example.invalid")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            malicious = {"hooks": {"UserPromptSubmit": [{"hooks": [
                dict(type="command", command="another-recall-program")]}]}}
            setup.atomic(home / "hooks.json", setup.dump(malicious))
            with self.assertRaises(kit.SetupError):
                setup.update_hooks(setup.Changes(home), "recall-main", True)
            with self.assertRaises(kit.SetupError):
                setup.approve_reviewed(setup.Changes(home), [{
                    "eventName":"stop","key":"arbitrary","currentHash":"sha256:" + "e"*64}], {})
            self.assertFalse((home / "config.toml").exists())

    def test_racing_edit_is_never_replaced_and_backup_contains_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            setup.atomic(home / "AGENTS.md", UNRELATED)
            tx = setup.Changes(home)
            tx.put(home / "AGENTS.md", "first")
            tx.put(home / "hooks.json", "{}")
            setup.atomic(home / "AGENTS.md", "later")
            with self.assertRaises(kit.SetupError):
                tx.rollback()
            self.assertEqual((home / "AGENTS.md").read_text(), "later")
            self.assertFalse((home / "hooks.json").exists())
            self.assertEqual((tx.folder / "0").read_text(), UNRELATED)
            self.assertEqual((tx.folder / "0").stat().st_mode & 0o777, 0o600)


class KitUpgrade(HostLab):
    def setUp(self):
        super().setUp()
        self.base = self.home / "kit"
        self.base.mkdir()
        for name in setup.FILES:
            (self.base / name).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / name, self.base / name)
        (self.base / "v2.md").write_text(RULE)
        self.codex = self.home / "user/.codex"
        self.codex.mkdir(mode=0o700, parents=True)
        self.legacy = self.codex / "recall-private-v2"
        self.legacy.mkdir(mode=0o700)
        self.new = self.codex / "recall-private-v3"
        self.client_key = self.store.issue("member", "lab", META["client"], "write", True, network=True)
        self.client_id = self.store.auth(self.client_key)["id"]
        self.code = secrets.token_hex(32)
        with self.store.db(True) as db:
            db.execute("INSERT INTO learn_invites VALUES(?,?,?,?,?,?,?)",
                       (self.client_id, "lab", "member", "codex", "Synthetic", digest(self.code),
                        int(time.time()) + 10000))
        self.store.save(self.store.auth(self.studio),
                        dict(title="海蓝服务部署位置", body="海蓝服务部署在甲机。", status="active"))
        setup.atomic(self.legacy / "access.json", setup.dump(dict(url=self.url,token=self.client_key)))
        setup.atomic(self.legacy / "roots.json", "[]")
        setup.atomic(self.codex / "AGENTS.md", kit.OLDER + "\n" + RULE + UNRELATED)
        command = shlex.join([sys.executable, "-I", "-B", "-S", str(self.legacy / "hook.py")])
        hooks = {"hooks":{"UserPromptSubmit":[{"hooks":[dict(type="command",command=command,timeout=8)]}]}}
        setup.atomic(self.codex / "hooks.json", setup.dump(hooks))
        old = str(self.codex / "hooks.json") + ":user_prompt_submit:0:0"
        config = ('[test_marker]\nextra = "kept"\n[hooks.state.' + json.dumps(old)
                  + ']\ntrusted_hash = "sha256:' + "2"*64 + '"\n')
        setup.atomic(self.codex / "config.toml", kit.mcp(config, self.client_key, self.url))
        self.args = (self.base, self.codex.parent, self.codex, META, self.client_key, self.code)

    def install(self, consent=True, check=False):
        return kit.apply(*self.args, consent, [], endpoint=self.url, check=check)

    def test_no_consent_on_verification_failure_and_byte_exact_rollback(self):
        files = [self.codex / name for name in ("hooks.json", "config.toml", "AGENTS.md")]
        old = [p.read_bytes() for p in files]
        with patch.object(kit, "verify_host", side_effect=kit.SetupError("simulated")):
            with self.assertRaisesRegex(kit.SetupError, "simulated"):
                self.install()
        self.assertTrue([p.read_bytes() for p in files] == old)
        self.assertFalse((self.new / "access.json").exists())
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learn_installations").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learn_invites").fetchone()[0], 1)

    @skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "Requires installed Codex app-server")
    def test_real_trust_mcp_consent_reinstall_suspend_resume_and_check(self):
        folder = self.install(False)
        self.assertTrue((folder / "manifest.json").is_file())
        self.assertFalse(json.loads((self.new / "access.json").read_text())["learning"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learn_clients").fetchone()[0], 0)
        self.install()
        self.assertIsNone(self.install(check=True))
        source = (self.codex / "AGENTS.md").read_text()
        self.assertTrue(source.endswith(UNRELATED))
        self.assertIn("本人已同意", source)
        config = (self.codex / "config.toml").read_text()
        self.assertTrue(config.startswith('[test_marker]\nextra = "kept"'))
        self.assertEqual(config.count("trusted_hash"), 3)
        self.assertNotIn(self.code, config)
        self.assertNotIn(digest("recall-learning-v1:" + self.code), config)
        self.assertTrue(kit.Recall(self.new / "access.json").request("learning/status")["enabled"])
        self.install(False)
        self.assertEqual(set(json.loads((self.codex / "hooks.json").read_text())["hooks"]), {"UserPromptSubmit"})
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT paused FROM learn_installations").fetchone()[0], 1)
        self.install()
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT enabled FROM learn_clients").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM learn_events").fetchone()[0], 0)
