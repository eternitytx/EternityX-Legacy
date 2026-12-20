"""No network, real home or platform client required."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import device_setup


class DeviceSetup(unittest.TestCase):
    def test_private_profiles_and_local_rollback(self):
        key, token, proof = "rka_" + "r"*44, "rka_" + "t"*44, "a"*64
        owner = "fixture"
        calls = []

        def connect(config, client_info=None):
            data = config
            self.assertEqual(data["key"], key)
            calls.append(data["channel"])
            return dict(token=token, learning_proof=proof if data["channel"] != "mcp" else "",
                        channel=data["channel"], client=("c" if data["program"] == "Conflicting" else "b")*32, user=owner, project="local")

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, HOME=tmp, CODEX_HOME=""), \
                patch.dict(sys.modules, {"adapters.device_mcp": argparse.Namespace(connect=connect)}):
            home = Path(tmp).resolve()
            kit = home / "kit"
            plugin = kit / "adapters/recall"
            plugin.mkdir(parents=True)
            (plugin / "plugin.yaml").write_text("name: recall\n")
            (kit / "adapters/device_mcp.py").write_text("# synthetic\n")
            (kit / "adapters/codex_hook.py").write_text("# synthetic\n")
            (home / ".codex").mkdir(mode=0o700)
            hooks = home / ".codex/hooks.json"
            hooks.write_text('{"hooks":{"Other":[]}}')
            with patch.object(device_setup, "BASE", kit):
                def run(channel, program):
                    args = argparse.Namespace(channel=channel, program=program, agent="", cwd=None,
                                              url="https://fixture.invalid")
                    result = device_setup.install(args, key)
                    for secret in (key, token, proof):
                        self.assertNotIn(secret, json.dumps(result))
                    cfg = Path(next(iter(result["mcpServers"].values()))["args"][-1])
                    self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(cfg.parent.stat().st_mode & 0o777, 0o700)
                    return cfg.parent

                mcp = run("mcp", "CLI")
                self.assertFalse((mcp / "access.json").exists())
                codex = run("codex", "Editor")
                self.assertNotEqual(mcp, codex)
                self.assertEqual(json.loads((codex / "access.json").read_text())["learning_proof"], proof)
                self.assertEqual(set(json.loads(hooks.read_text())["hooks"]),
                                 {"Other", "UserPromptSubmit", "Stop", "SessionEnd"})
                hermes = run("hermes", "Shell")
                self.assertTrue((hermes / "hermes/plugins/recall/plugin.yaml").exists())
                self.assertEqual(json.loads((hermes / "hermes/recall.json").read_text())["token"], token)
                before = hooks.read_bytes()
                with self.assertRaises(device_setup.setup.SetupError):
                    run("codex", "Conflicting")
                self.assertEqual(hooks.read_bytes(), before)
                self.assertEqual(len(list((home / ".recall/devices").glob("*/device.json"))), 3)
                owner = "different"
                with self.assertRaises(ValueError):
                    run("mcp", "CLI")
                self.assertEqual(json.loads((mcp / "identity.json").read_text())["user"], "fixture")
                self.assertEqual(calls, ["mcp", "codex", "hermes", "codex", "mcp"])
