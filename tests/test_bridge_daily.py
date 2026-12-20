"""Daily adapters in disposable homes, with synthetic inputs and no model calls."""

import json
import os
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
from unittest import skipUnless

from adapters import Recall
from adapters.codex_hook import run
from connect import provision
from test_project_draft import DRAFT, HostLab, ROOT


class DailyTest(HostLab):
    def setUp(self):
        super().setUp()
        self.workspace = self.home / "workspace"
        self.workspace.mkdir()
        self.config.write_text(json.dumps(dict(
            url=self.url, token=self.store.issue("member", "lab", "Codex", "write", True)
        )))
        self.codex = provision(self.home / "codex", self.config, "codex", self.workspace, capture="explicit")
        self.config.write_text(json.dumps(dict(
            url=self.url, token=self.store.issue("member", "lab", "Hermes", "write", True)
        )))
        self.hermes = provision(self.home / "hermes", self.config, "hermes", capture="explicit")
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        self.provider = RecallProvider()
        self.provider.initialize("local", hermes_home=self.hermes, platform="cli")
        self.provider.on_turn_start(1, "主题")

    def event(self, text, **fields):
        return dict(dict(hook_event_name="UserPromptSubmit", cwd=str(self.workspace),
                         prompt=text, session_id="session", turn_id="turn"), **fields)

    def test_automatic_paths_private_and_bound(self):
        p = self.provider
        with patch.object(Recall, "request", side_effect=AssertionError) as send:
            for text in ("用户：请记录", "查询 /Users/sample/info", "ｔｏｋｅｎ＝example",
                         "资料 person@example.test", "联系方式 13800000000", "禁止调用记忆",
                         "历史\n助手说", "示例 HTTPS://example.test", "a\u200bb", "/private/dir"):
                for prompt in (text, "记住：" + text):
                    self.assertFalse(run(self.event(prompt), self.codex / "recall.json"))
                    self.assertFalse(p.prefetch(prompt))
                    self.assertFalse(p.sync_turn(prompt, "irrelevant"))
            self.assertFalse(p.prefetch("题" * 321))
            self.assertFalse(p.prefetch("记住：明确指令只走保存"))
            (self.workspace / "other").symlink_to(self.home)
            for kwargs in ({"agent_id": "other"}, {"is_bot": True}, {"role": "assistant"},
                           {"cwd": str(self.workspace / "other")}, {"cwd": "."}):
                self.assertFalse(run(self.event("普通主题", **kwargs), self.codex / "recall.json"))
            for kwargs in ({"agent_id": "child"}, {"author_id": "wrong"}, {"turn_author": {"is_bot": True}}):
                for tool in ("recall_read", "recall_search"):
                    response = p.handle_tool_call(tool, dict(query="历史", memory_id="a"*32), **kwargs)
                    self.assertIn("error", json.loads(response))
            for extra in (dict(platform="cron"), dict(platform="cli", parent_session_id="child")):
                p.initialize("fork", hermes_home=self.hermes, **extra)
                p.on_turn_start(1, "主题")
                self.assertFalse(p.prefetch("普通主题"))
                self.assertFalse(p.sync_turn("记住：不可发送", "irrelevant"))
            send.assert_not_called()

    def test_context_does_not_cross_sessions(self):
        p = self.provider

        def late(*args, **kwargs):
            p.on_session_switch("other")
            return {"text": "旧资料", "items": [{}]}

        with patch.object(p.api, "request", side_effect=late):
            self.assertFalse(p.prefetch("旧问题"))
            self.assertIsNone(p.recall_status())
        p.on_turn_start(1, "新问题")
        with patch.object(p.api, "request", side_effect=OSError):
            self.assertFalse(p.prefetch("新问题"))
            self.assertIsNone(p.recall_status())

    def _env(self):
        return dict(PATH=os.environ["PATH"], HOME=str(self.home), TMPDIR=str(self.home),
                    PYTHONDONTWRITEBYTECODE="1", LANG="en_US.UTF-8")

    def _hermes(self, step):
        subprocess.run([os.environ["RECALL_HERMES_PYTHON"], "-B", str(ROOT / "tests/daily_host.py"), step],
                       cwd=self.workspace, check=True, timeout=30,
                       env=dict(self._env(), HERMES_HOME=str(self.hermes),
                                PYTHONPATH=os.environ["RECALL_HERMES_SOURCE"]))

    def _codex(self, continue_task=False):
        env = dict(self._env(), CODEX_HOME=str(self.codex))
        if continue_task:
            env["RECALL_TEST_CONTINUE"] = "1"
        subprocess.run([sys.executable, "-B", str(ROOT / "tests/project_host.py")],
                       cwd=self.workspace, env=env, input=json.dumps(DRAFT), text=True,
                       check=True, timeout=45)

    def _approve(self):
        headers = {"Authorization": "Bearer " + self.studio}
        base = self.url + "/v1/studio/reviews"
        item, = self.http.get(base, headers=headers).json()["items"]
        draft = item["candidate"]
        decision = self.http.post(base + "/resolve", headers=headers, json={
            "action": "accept", "id": draft["id"], "revision": draft["revision"]
        })
        decision.raise_for_status()
        return decision.json()["receipt"]

    def _undo(self, receipt):
        self.http.post(self.url + "/v1/studio/reviews/undo",
                       headers={"Authorization": "Bearer " + self.studio},
                       json={"receipt": receipt}).raise_for_status()

    @skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed hosts")
    def test_native_codex_and_hermes_round_trip(self):
        # Execute the generated command directly. Do not alter Codex hook trust.
        cmd = json.loads((self.codex / "hooks.json").read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]

        def invoke(text):
            result = subprocess.run(shlex.split(cmd["command"]), input=json.dumps(self.event(text)),
                                    text=True, capture_output=True, timeout=10, check=True, env=self._env())
            return json.loads(result.stdout)

        self.assertIn("已保存", invoke("记住：青枫交接记录在周五")["systemMessage"])
        self._hermes("receive")
        self.assertIn("海星复核", invoke("海星复核")["hookSpecificOutput"]["additionalContext"])
        self._codex()
        api = Recall(self.hermes / "recall.json")
        self.assertFalse(api.handoff(DRAFT["topic"], branch=DRAFT["branch"])["items"])
        receipt = self._approve()
        self._hermes("check")
        self._undo(receipt)
        self.assertFalse(api.handoff(DRAFT["topic"], branch=DRAFT["branch"])["items"])

    @skipUnless(os.getenv("RECALL_TEST_PROJECT_HOSTS") == "1", "installed hosts")
    def test_same_task_hermes_request_codex_evidence_hermes_verification(self):
        # The unique requirement ID is generated inside Hermes. Codex can only
        # learn it by reading the approved handoff for this exact topic/branch.
        api = Recall(self.hermes / "recall.json")

        def stages():
            result = api.handoff(DRAFT["topic"], branch=DRAFT["branch"])
            self.assertEqual(result["release"], "unknown")
            return {item["stage"] for item in result["items"]}

        self._hermes("request")
        self.assertEqual(stages(), set())
        self._approve()
        self.assertEqual(stages(), {"proposed"})
        self._codex(continue_task=True)
        self.assertEqual(stages(), {"proposed"})
        tested = self._approve()
        self._hermes("verify")
        self.assertEqual(stages(), {"proposed", "tested"})
        self._undo(tested)
        self.assertEqual(stages(), {"proposed"})
        self.assertFalse(api.handoff(DRAFT["topic"], branch="main")["items"])
        self.inference.assert_not_called()
