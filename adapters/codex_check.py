"""Read Codex hook metadata only. Never run inspected commands or change trust."""

import asyncio
import json
import os
import shlex
from pathlib import Path

from . import Recall
from .codex_hook import in_scope


def _metadata(hook, cwd, config, event="userPromptSubmit"):
    if hook.get("eventName") != event or not isinstance(hook.get("command"), str):
        return None
    try:
        args = shlex.split(hook["command"])
    except ValueError:
        return None
    if len(args) < 3 or Path(args[-2]).name != "codex_hook.py":
        return None
    script, profile = Path(args[-2]), Path(args[-1])
    if config and (not profile.is_absolute() or profile.resolve() != config):
        return None
    # Only the caller-specified config and this exact project entry point
    # have known workspace semantics. Custom installations require review.
    scope = "unknown"
    if config and script.is_absolute() and script.resolve() == Path(__file__).with_name("codex_hook.py").resolve():
        try:
            scope = "inside" if in_scope(Recall(config), cwd) else "outside"
        except (ValueError, TypeError, OSError, RuntimeError, KeyError):
            scope = "invalid"
    trust = hook.get("trustStatus")
    return {
        "trust": trust if trust in ("trusted", "managed", "modified", "untrusted") else "unknown",
        "enabled": hook.get("enabled") is True,
        "scope": scope,
        "synchronous": hook.get("async") is False,
    }


def summary(data, cwd, config=None):
    if len(data) != 1 or Path(data[0]["cwd"]).resolve() != cwd:
        raise ValueError("Codex returned an unexpected working directory")
    entry = data[0]
    hooks = [r for h in entry["hooks"] if (r := _metadata(h, str(cwd), config))]
    trusted = [h for h in hooks if h["enabled"] and h["trust"] in ("trusted", "managed")]
    answer = {
        "hooks": hooks,
        "enabled_trusted": len(trusted),
        "duplicate": len(trusted) > 1,
        "warnings": len(entry.get("warnings", [])),
        "errors": len(entry.get("errors", [])),
    }
    if config:
        try:
            from .recall import activity

            client = Recall(config)
            if client.learning:
                answer["callbacks"] = {}
                for event in ("userPromptSubmit", "stop", "sessionEnd"):
                    group = [r for h in entry["hooks"] if (r := _metadata(h, str(cwd), config, event))]
                    usable = [r for r in group if r["enabled"] and r["trust"] in ("trusted", "managed")]
                    answer["callbacks"][event] = dict(registered=len(group), trusted=len(usable))
                answer["learning"] = activity.snapshot(client)
        except Exception:
            answer["learning"] = {"error": "unavailable"}
    return answer


async def check(cwd, config=None):
    """Query hooks/list for this directory without starting a thread or model turn."""
    cwd = Path(cwd).expanduser().resolve(strict=True)
    if not cwd.is_dir():
        raise ValueError("请选择一个目录")
    if config:
        config = Path(config).expanduser().resolve(strict=True)
    env = {key: os.environ[key] for key in (
        "PATH", "HOME", "LANG", "SHELL", "USER", "TMPDIR", "CODEX_HOME",
    ) if key in os.environ}
    proc = await asyncio.create_subprocess_exec(
        "codex", "app-server", cwd=cwd, env=env, limit=2**20,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )

    async def rpc(method, params, seq=None):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if seq is not None:
            msg["id"] = seq
        proc.stdin.write(json.dumps(msg).encode() + b"\n")
        await proc.stdin.drain()
        if seq is not None:
            while line := await proc.stdout.readline():
                reply = json.loads(line)
                if reply.get("id") == seq:
                    return reply["result"]
            raise RuntimeError("Codex app-server disconnected")

    try:
        async with asyncio.timeout(8):
            await rpc("initialize", {
                "clientInfo": {"name": "recall_check", "version": "1"},
                "capabilities": {"experimentalApi": True},
            }, 1)
            await rpc("initialized", {})
            result = await rpc("hooks/list", {"cwds": [str(cwd)]}, 2)
            return summary(result["data"], cwd, config)
    finally:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except TimeoutError:
                proc.kill()
                await proc.wait()
