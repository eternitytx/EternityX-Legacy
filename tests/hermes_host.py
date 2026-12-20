"""Load via the installed Hermes runtime after selecting an isolated home."""

import os
import json
import pathlib
import sys

os.environ["HERMES_HOME"] = sys.argv[1]
from agent.memory_manager import MemoryManager
from hermes_constants import get_hermes_home
from plugins.memory import load_memory_provider

home = pathlib.Path(sys.argv[1]).resolve()
print("isolated home", pathlib.Path(get_hermes_home()).resolve() == home)
assert pathlib.Path(get_hermes_home()).resolve() == home
p = load_memory_provider("recall", register_skills=False)
assert p is not None and p.is_available(), "plugin unavailable"
mgr = MemoryManager()
mgr.add_provider(p)
mgr.initialize_all("test-session", hermes_home=str(home), platform="cli", agent_context="primary")
mgr.on_turn_start(1, "青枫排期")
handoff_enabled = os.environ.get("RECALL_TEST_HANDOFF") == "1"
if handoff_enabled:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
    from host_handoff import QUERY, verify

    assert "recall_handoff" in {s["function"]["name"] for s in p.get_tool_schemas()}
    verify(json.loads(p.handle_tool_call("recall_handoff", QUERY, session_id="test-session")))
materials = json.loads(
    p.handle_tool_call(
        "recall_search", dict(query="青枫样本", target="library"), session_id="test-session"
    )
)
manual = json.loads(
    p.handle_tool_call(
        "recall_read",
        dict(memory_id=materials["items"][0]["id"], target="library"),
        session_id="test-session",
    )
)
assert "独立资料" in manual["body"]
context = mgr.prefetch_all("青枫排期", session_id="test-session")
assert "青枫排期" in context and "Codex" in context, context
mgr.sync_all("记住：青枫排期的验收代号为海星九号", "不应写入回复内容", session_id="test-session")
# No assistant, delegated agent, bot or other author is allowed to write through the bound profile.
from unittest.mock import patch

with patch.object(p.api, "request") as send:
    p.on_turn_start(2, "外部", author_id="someone")
    assert p.prefetch("项目") == ""
    p.sync_turn("记住：不可写入", "占位", turn_author={"id": "someone"})
    p.on_turn_start(3, "机器人", author_is_bot=True)
    if handoff_enabled:
        assert "error" in json.loads(p.handle_tool_call("recall_handoff", QUERY))
    p.sync_turn("记住：不可写入", "占位")
    p.on_turn_start(4, "本地")
    assert p.prefetch("项目", session_id="other") == ""
    p.sync_turn("记住：不可写入", "占位", session_id="other")
    p.api.author = "bound"
    p.local = False
    p.on_turn_start(5, "已绑定", author_id="bound")
    assert p.ready
    p.sync_turn("记住：不可写入", "占位", turn_author={"id": "another"})
    p.on_session_switch("fresh")
    assert not p.ready
    p.on_turn_start(6, "其他", author_id="another")
    assert not p.ready
    if handoff_enabled:
        assert "error" in json.loads(p.handle_tool_call("recall_handoff", QUERY))
    send.assert_not_called()
mgr.shutdown_all()
print("Hermes native provider prefetch/sync OK")
