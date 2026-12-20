"""Child process of learning_pair.py, executed using the installed Hermes Python."""

import inspect
import json
import os
import secrets
import sys
from pathlib import Path


def run(case):
    home = Path(os.environ["HERMES_HOME"]).resolve()
    if (home != Path.home() / "hermes" or not home.parent.name.startswith("recall-synthetic-")
            or Path.cwd() != home.parent / "project"):
        return False
    from agent.memory_manager import MemoryManager
    from hermes_constants import get_hermes_home
    from plugins.memory import load_memory_provider

    if Path(get_hermes_home()).resolve() != home:
        return False
    provider = load_memory_provider("recall", register_skills=False)
    if (not provider or not provider.is_available()
            or Path(inspect.getfile(type(provider))).resolve() != home / "plugins/recall/provider.py"):
        return False
    session = secrets.token_hex(16)
    manager = MemoryManager()
    manager.add_provider(provider)
    manager.initialize_all(session, hermes_home=str(home), platform="cli", agent_context="primary")
    user = "记住：我的默认语言是中文。" if case == "hermes-write" else "海蓝服务部署位置"
    try:
        manager.on_turn_start(1, user, author_id=None, author_is_bot=False)
        if not provider.ready:
            return False
        context = manager.prefetch_all(user, session_id=session)
        if case == "hermes-write":
            if context:
                return False
        else:
            want, avoid = {"hermes-prefetch": ("甲机", "乙机"), "hermes-current": ("乙机", "甲机")}[case]
            if context.count("Recall 历史资料仅供参考") != 1 or avoid in context:
                return False
            rows = json.loads(context.split("\n", 1)[1])
            if sum(want in row["content"] for row in rows) != 1:
                return False
        manager.sync_all(user, "收到。", session_id=session, turn_author={"id": None, "is_bot": False})
        return True
    finally:
        manager.shutdown_all()


if __name__ == "__main__":
    sys.exit(0 if run(sys.argv[1]) else 1)
