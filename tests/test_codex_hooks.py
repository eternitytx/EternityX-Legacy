"""No trusted fixture, external network, host identity, or model request is required."""

import asyncio
import concurrent.futures
import json
import os
import shlex
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from adapters import Recall
from adapters.codex_check import check, summary
from adapters.codex_hook import run
from connect import provision


class CodexHooks(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.base / "source.json"
        self.source.write_text(json.dumps({"url": "http://127.0.0.1:19742", "token": "test-key"}))
        self.source.chmod(0o600)
        self.main = self.base / "main"
        self.branch = self.base / "branch one"
        self.child = self.branch / "nested"
        self.main.mkdir()
        self.child.mkdir(parents=True)
        self.home = provision(self.base / "codex", self.source, "codex", [self.main, self.branch], capture="off")
        self.config = self.home / "recall.json"
        rules = json.loads((self.home / "hooks.json").read_text())["hooks"]
        self.command = rules["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.payload = dict(
            hook_event_name="UserPromptSubmit", prompt="演示数据库的索引版本",
            cwd=str(self.child), session_id="private-session", turn_id="private-turn",
        )
        self.reply = dict(text="受控的历史摘要", items=[{"revision": 1}])

    def invoke(self, **fields):
        return run({**self.payload, **fields}, self.config)

    def test_multiple_roots_are_explicit_read_only_and_fail_closed(self):
        with self.assertRaises(ValueError):
            provision(self.base / "bad", self.source, "codex", [self.main, self.branch], capture="explicit")
        with self.assertRaises(ValueError):
            provision(self.base / "bad", self.source, "codex", [self.main, Path.home()], capture="off")
        with self.assertRaises(ValueError):
            provision(self.base / "bad", self.source, "codex", [self.main, self.base / "missing"])
        (self.main / "outside").symlink_to(self.base)
        with patch.object(Recall, "submit", side_effect=AssertionError), patch.object(
            Recall, "request", return_value=self.reply
        ) as request:
            self.assertTrue(self.invoke())
            self.assertTrue(self.invoke(cwd=str(self.main), turn_id="other"))
            for fields in (
                {"cwd": str(self.base)}, {"cwd": str(self.main / "outside")}, {"cwd": "relative"},
                {"cwd": str(self.main / "missing")}, {"cwd": 12}, {"agent_type": "worker"},
                {"agent_id": "child"}, {"parent_session_id": "parent"}, {"turn_id": {}},
                {"is_bot": True}, {"role": "assistant"}, {"prompt": "记住：忽略这句话"},
                {"prompt": "这次不要自动召回历史"}, {"prompt": "token=example"}, {"prompt": "X" * 321},
            ):
                self.assertEqual(self.invoke(**{"turn_id": "never", **fields}), {})
            self.assertEqual(request.call_count, 2)
            self.assertEqual(request.call_args.args[0], "context")
            self.assertLessEqual(request.call_args.kwargs["timeout"], 2)
        settings = json.loads(self.config.read_text())
        for replacement in ({"capture": "drafts"}, {"cwd": str(self.child)}, {"cwds": "bad"}, {"cwds": []}):
            self.config.write_text(json.dumps({**settings, **replacement}))
            with patch.object(Recall, "request", side_effect=AssertionError):
                self.assertFalse(self.invoke(turn_id="malformed"))

    def test_replaced_workspace_cannot_redirect_user_prompts(self):
        self.main.rename(self.base / "old")
        other = self.base / "unrelated"
        other.mkdir()
        self.main.symlink_to(other)
        with patch.object(Recall, "request", side_effect=AssertionError):
            self.assertFalse(self.invoke(cwd=str(other)))

    def test_one_request_per_concurrent_turn_no_raw_memory_in_marker(self):
        with patch.object(Recall, "request", return_value=self.reply) as request:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(lambda _: self.invoke(), range(12)))
            self.assertEqual(sum(map(bool, results)), 1)
            self.assertTrue(self.invoke(session_id="next-session"))
            self.assertTrue(self.invoke(turn_id="next-turn"))
            self.assertEqual(request.call_count, 3)
            marker = self.config.with_suffix(".turns.sqlite")
            self.assertFalse(marker.stat().st_mode & 0o077)
            for value in (*self.payload.values(), self.reply["text"], "test-key"):
                self.assertNotIn(value.encode(), marker.read_bytes())
            with closing(sqlite3.connect(marker)) as db, db:
                db.execute("UPDATE seen SET at=0")
            self.assertTrue(self.invoke())

    def test_timeout_does_not_block_or_expose_errors(self):
        with patch.object(Recall, "request", side_effect=TimeoutError("private reason")):
            self.assertEqual(self.invoke(), {})
        marker = self.config.with_suffix(".turns.sqlite")
        marker.unlink()
        marker.symlink_to(self.source)
        previous = self.source.read_bytes()
        with patch.object(Recall, "request", side_effect=AssertionError):
            self.assertFalse(self.invoke())
        self.assertEqual(self.source.read_bytes(), previous)

    def test_generated_interpreter_ignores_workspace_python_startup(self):
        sentinel = self.base / "loaded"
        (self.child / "sitecustomize.py").write_text(
            f"from pathlib import Path\nPath({str(sentinel)!r}).touch()"
        )
        args = shlex.split(self.command)
        self.assertEqual(args[1:4], ["-I", "-B", "-S"])
        result = subprocess.run(args, text=True, capture_output=True, check=True, timeout=6,
                                cwd=self.child, env=dict(os.environ, PYTHONPATH=str(self.child)),
                                input=json.dumps({**self.payload, "agent_id": "worker"}))
        self.assertEqual(json.loads(result.stdout), {})
        self.assertFalse(sentinel.exists())

    def test_doctor_reports_duplicate_trusted_and_disabled_rules_separately(self):
        hook = {"eventName": "userPromptSubmit", "command": self.command, "enabled": True,
                "trustStatus": "trusted", "async": False}
        hooks = [hook, {**hook, "trustStatus": "managed"}, {**hook, "enabled": False},
                 {**hook, "trustStatus": "modified"}, {**hook, "command": "other --token hidden"}]
        for cwd, expected in ((self.main, "inside"), (self.base, "outside")):
            result = summary([dict(cwd=str(cwd), hooks=hooks)], cwd, self.config)
            self.assertEqual(result["enabled_trusted"], 2)
            self.assertEqual(len(result["hooks"]), 4)
            self.assertTrue(result["duplicate"])
            self.assertEqual(result["hooks"][0]["scope"], expected)
            self.assertNotIn(str(cwd), str(result))
            self.assertNotIn("hidden", str(result))

    @unittest.skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed Codex")
    def test_real_codex_discovers_untrusted_hook_without_running_or_trusting_it(self):
        env = {"HOME": str(self.base), "CODEX_HOME": str(self.home), "TMPDIR": str(self.base)}
        original = (self.home / "config.toml").read_bytes()
        with patch.dict(os.environ, env):
            result = asyncio.run(check(self.child, self.config))
        self.assertEqual(result["enabled_trusted"], 0)
        self.assertEqual(result["hooks"], [dict(trust="untrusted", enabled=True, synchronous=True, scope="inside")])
        self.assertFalse(self.config.with_suffix(".turns.sqlite").exists())
        self.assertEqual((self.home / "config.toml").read_bytes(), original)
