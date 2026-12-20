"""Synthetic primary CLI session in a fresh, isolated Hermes home."""

import json
import os
import sys
import secrets

from agent.memory_manager import MemoryManager
from agent.agent_init_memory_provider import resolve_memory_provider
from hermes_cli.config import load_config


def run(step):
    name = load_config()["memory"]["provider"]
    assert name == "recall"
    provider = resolve_memory_provider(name)
    manager = MemoryManager()
    manager.add_provider(provider)
    assert manager.initialize_for_agent(session_id="primary", hermes_home=os.environ["HERMES_HOME"],
                                        platform="cli", agent_context="primary")
    try:
        visible = {t["name"] for t in manager.get_all_tool_schemas()}
        assert "recall_consult" not in visible
        assert "recall_propose_project" in visible
        assert visible <= manager.get_all_tool_names(), "visible tools must also have routes"
        manager.on_turn_start(1, "青枫交接记录" if step == "receive" else "桦木任务交接")
        assert json.loads(manager.handle_tool_call(
            "recall_consult", dict(query="示例", consent=True), session_id="primary"
        ))["error"] == "consult_disabled"
        if step == "receive":
            result = manager.prefetch_all("青枫交接记录", session_id="primary")
            assert "周五" in result
            assert "Recall" in manager.describe_recall()
            manager.on_turn_start(2, "记住：海星复核")
            assert not manager.prefetch_all("记住：海星复核", session_id="primary")
            assert not manager.describe_recall()
            manager.sync_all("记住：海星复核", "回复不能自动进入记忆", session_id="primary")
        elif step == "request":
            request = dict(topic="桦木", branch="feature/test", title="复核需求",
                           body="提交隔离检查结果并注明需求编号。", stage="proposed",
                           evidence="需求编号 RH-" + secrets.token_hex(5), event_id="request-1", consent=True)
            result = json.loads(manager.handle_tool_call(
                "recall_propose_project", request, session_id="primary"
            ))
            assert result["status"] == "draft" and result["scope"] == "private"
        else:
            def handoff(branch):
                return json.loads(manager.handle_tool_call(
                    "recall_handoff", dict(topic="桦木", branch=branch), session_id="primary"
                ))
            assert not handoff("main")["items"]
            receipt = handoff("feature/test")
            assert receipt["release"] == "unknown"
            by_stage = {item["stage"]: item for item in receipt["items"]}
            assert "隔离检查第七次通过" in receipt["text"]
            assert by_stage["tested"]["client"] == "Codex"
            if step == "verify":
                assert set(by_stage) == {"proposed", "tested"}
                assert by_stage["proposed"]["client"] == "Hermes"
                reference = by_stage["proposed"]["evidence"]
                assert reference.startswith("需求编号 RH-")
                assert by_stage["tested"]["evidence"] == "隔离检查第七次通过，" + reference
    finally:
        manager.shutdown_all()


if __name__ == "__main__":
    run(sys.argv[1])
