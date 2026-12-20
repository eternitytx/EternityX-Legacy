"""End-to-end learning against a real, temporary Recall HTTP service using only local rules."""

import json
import shlex
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

from connect import provision
from test_agent import until
from test_project_draft import HostLab


class HostLearningStore(HostLab):
    def manage(self, op="overview", **fields):
        if op != "overview":
            fields["version"] = self.manage()["version"]
        result = self.http.post("/v1/studio/learning", json=dict(op=op, **fields),
                                headers={"Authorization": "Bearer " + self.studio})
        self.assertEqual(result.status_code, 200)
        return result.json()

    def test_codex_user_and_assistant_review_then_hermes_return(self):
        self.manage("settings", enabled=True, policy="balanced", model="rules", threshold=.94)
        hermes = self.store.issue("member", "lab", "Hermes", "write", True)
        for channel, credential in (("hermes", hermes), ("codex", self.writer)):
            self.manage("client", enabled=True, channel=channel, device="Synthetic",
                        client=self.store.auth(credential)["id"])
        profile = provision(self.home / "codex", self.config, "codex", self.home,
                            capture="explicit", learning=True)
        self.config.write_text(json.dumps(dict(url=self.url, token=hermes)))
        native = provision(self.home / "hermes", self.config, "hermes", capture="explicit", learning=True)
        commands = json.loads((profile / "hooks.json").read_text())["hooks"]

        def emit(event, **fields):
            argv = shlex.split(commands[event][0]["hooks"][0]["command"])
            request = dict(hook_event_name=event, cwd=str(self.home), session_id="host", turn_id="turn", **fields)
            p = subprocess.run(argv, input=json.dumps(request), text=True, capture_output=True, check=True,
                               timeout=6, cwd=self.home)
            self.assertEqual(json.loads(p.stdout), {})

        emit("UserPromptSubmit", prompt="记住：我的默认语言是中文。")
        until(lambda: any(item["status"] == "added" for item in self.manage()["items"]))
        emit("Stop", stop_hook_active=False, last_assistant_message="蓝杉项目的回归测试已通过。")
        until(lambda: any(item["status"] == "pending" for item in self.manage()["items"]))
        rows = self.manage()["items"]
        self.assertEqual({(row["origin"], row["status"]) for row in rows},
                         {("assistant", "pending"), ("user", "added")})
        with patch.dict(sys.modules, {"agent.memory_provider": SimpleNamespace(MemoryProvider=object)}):
            from adapters.recall.provider import RecallProvider
        provider = RecallProvider()
        provider.initialize("native", hermes_home=native, platform="cli", agent_context="primary")
        provider.on_turn_start(1, "默认语言")

        def search(query):
            result = provider.handle_tool_call("recall_search", {"query": query}, session_id="native")
            return json.loads(result)["items"]

        self.assertTrue(any("中文" in row["body"] for row in search("默认语言")))
        self.assertFalse(any("回归测试" in row["body"] for row in search("蓝杉项目")))
        pending = next(row for row in rows if row["origin"] == "assistant")
        self.manage("approve", ids=[pending["id"]])
        self.assertTrue(any("回归测试" in row["body"] for row in search("蓝杉项目")))
        message = "记住：海蓝项目的代号为紫藤。"
        provider.on_turn_start(2, message)
        self.assertEqual(provider.sync_turn(message, "收到。", session_id="native"), {"status": "pending"})
        until(lambda: any("紫藤" in item["body"] for item in self.client.search("海蓝项目")))
        self.inference.assert_not_called()
