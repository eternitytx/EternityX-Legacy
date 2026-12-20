"""Exercise the installed Hermes manager in a caller-supplied disposable profile only."""

import os
import sys
from pathlib import Path

from agent.memory_manager import MemoryManager
from hermes_constants import get_hermes_home
from plugins.memory import load_memory_provider


home = Path(os.environ["HERMES_HOME"]).resolve()
assert Path(get_hermes_home()).resolve() == home and home.parent == Path(os.environ["HOME"]).resolve()
platform = sys.argv[1]
actor = None if platform == "cli" else "actor"
route = {} if not actor else dict(chat_type="dm", user_id=actor, gateway_session_key="agent:main:qqbot:dm:test")
provider = load_memory_provider("recall", register_skills=False)
assert provider and provider.is_available()
manager = MemoryManager()
manager.add_provider(provider)
manager.initialize_all("synthetic-session", hermes_home=str(home), platform=platform, agent_context="primary", **route)
user = "我想看看进度。项目已决定使用蓝杉方案。"
answer = "蓝杉项目的回归测试已通过。"
manager.on_turn_start(1, user, author_id="unknown")
assert not provider.ready
manager.on_turn_start(2, user, author_id=actor, author_is_bot=False)
assert provider.ready
assert "受控召回" in manager.prefetch_all(user, session_id="synthetic-session")
manager.sync_all(user, answer, session_id="synthetic-session", turn_author={"id": actor, "is_bot": False},
                 messages=[{"role": "tool", "content": "never save raw tools"}])
manager.shutdown_all()
