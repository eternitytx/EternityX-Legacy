"""Run only from test_hermes_turn_guard with a disposable installed-plugin home."""

import os
import sys
import threading
from pathlib import Path
from unittest.mock import patch


home = Path(os.environ["HERMES_HOME"]).resolve()
assert home == Path.home() / "hermes" and home.parent == Path.cwd()
assert home.parent.name.startswith("recall-hermes-guard-")

from agent.agent_init_memory_provider import _memory_provider_init_kwargs
from agent.agent_init_params import _GATEWAY_IDENTITY_PARAMS
from agent.delegation_context import delegated_child_context
from agent.memory_manager import MemoryManager
from agent.turn_context import _memory_turn_start_and_prefetch
from gateway.session_context import clear_session_vars, set_session_vars
from gateway.session_finite import finite_turn_scope
from plugins.memory import load_memory_provider


FACT = "我确认陶土表单的负责人是叶棠。"
ANSWER = "陶土表单的回归测试已通过。"


class Host:
    _session_db = session_cwd = None
    _user_turn_count = 0

    def __init__(self, platform, sid="synthetic", side=False, **route):
        self.session_id, self.side_agent, self.platform = sid, side, platform
        for key in _GATEWAY_IDENTITY_PARAMS:
            setattr(self, "_" + key, route.get(key))
        self.provider = load_memory_provider("recall", register_skills=False)
        assert self.provider and self.provider.is_available()
        module = sys.modules[type(self.provider).__module__]
        assert Path(module.__file__).resolve() == home / "plugins/recall/provider.py"
        self.module = module
        self._memory_manager = MemoryManager()
        self._memory_manager.add_provider(self.provider)
        self._memory_manager.initialize_all(**_memory_provider_init_kwargs(self, platform))

    def _emit_status(self, *args):
        pass

    _emit_warning = _emit_status

    def start(self, message, author=None):
        self._user_turn_count += 1
        return _memory_turn_start_and_prefetch(self, message, author, "")


def denied(host, author=None):
    with patch.object(host.provider.api, "request") as request, patch.object(host.module.delivery, "hermes") as write:
        assert not host.start(FACT, author)
        host._memory_manager.sync_all(FACT, ANSWER, session_id=host.session_id, turn_author=author)
        host._memory_manager.shutdown_all()
        request.assert_not_called()
        write.assert_not_called()


denied(Host("cli", sid="bg_061422_fefffd", side=True))
denied(Host("cli", side=True))
denied(Host(None))
denied(Host("cli"), {"name": "unverified", "id": None, "is_bot": False})
with finite_turn_scope(True):
    denied(Host("cli"))
with finite_turn_scope(True, unattended=True):
    denied(Host("tui"))
with delegated_child_context():
    denied(Host("cli"))

route = "agent:main:qqbot:dm:synthetic"
member = {"id": "member", "name": "Member", "is_bot": False}
for actor in ("outsider", "member"):
    tokens = set_session_vars(platform="qqbot", user_id="member", actor_id=actor, session_key=route, chat_type="dm")
    try:
        with finite_turn_scope(True):
            host = Host("qqbot", user_id="member", chat_type="dm", gateway_session_key=route)
            if actor == "outsider":
                denied(host, member)
            else:
                with patch.object(host.provider.api, "request", return_value={"text": "fixture", "items": [{}]}), \
                        patch.object(host.module.delivery, "hermes", return_value=True) as write:
                    assert host.start(FACT, member) == "fixture"
                    host._memory_manager.sync_all(FACT, ANSWER, session_id=host.session_id, turn_author=member)
                    host._memory_manager.shutdown_all()
                    write.assert_called_once()
    finally:
        clear_session_vars(tokens)

host = Host("cli")
manager = host._memory_manager
release, entered = threading.Event(), threading.Event()
with patch.object(host.provider.api, "request", return_value={"text": "fixture", "items": [{}]}) as request, \
        patch.object(host.module.delivery, "hermes", return_value=True) as write:
    # Saturate the real serialized executor so that turn N's sync runs after N+1's veto.
    manager._submit_background(lambda: (entered.set(), release.wait(3)))
    try:
        assert entered.wait(2)
        assert host.start(FACT) == "fixture"
        manager.sync_all(FACT, ANSWER, session_id=host.session_id)
        refusal = "不要保存这轮内容。"
        assert not host.start(refusal)
        manager.sync_all(refusal, ANSWER, session_id=host.session_id)
    finally:
        release.set()
        manager.shutdown_all()
    request.assert_called_once()
    write.assert_called_once()
    assert write.call_args.args[-2:] == (FACT, ANSWER)
