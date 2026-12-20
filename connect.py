"""Provision an isolated harness or check an existing credential without reading any memories."""

import argparse
import asyncio
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

from adapters import Recall

BASE = Path(__file__).resolve().parent
KINDS = ("codex", "hermes", "mcp", "bridge")
CAPTURE = ("off", "explicit", "drafts")


def check_grants(api):
    rights = api.request("capabilities")
    if rights.get("access") not in ("read", "write") or rights.get("version") != 1:
        raise ValueError("请使用版本 1 对应的客户端凭证")
    return rights


def provision(root, config, kind, cwd=None, *, capture=None, offline_queue=None, author_id=None,
              allow_consult=None, startup=False, learning=False, learning_identity=None, codex_home=None):
    if kind not in KINDS:
        raise ValueError("未知的客户端类型")
    source = Recall(config)
    root = Path(root).expanduser().resolve()
    if root.exists():
        raise FileExistsError("请使用全新的输出目录，避免影响原有配置")
    settings = {
        "url": source.url,
        "token": source.token,
        "capture": source.capture if capture is None else capture,
    }
    if (source.allow_consult if allow_consult is None else allow_consult is True):
        settings["allow_consult"] = True
    if source.private_http:
        settings["allow_private_http"] = True
    if settings["capture"] not in CAPTURE:
        raise ValueError("不支持的采集模式")
    if learning_identity is not None or codex_home is not None:
        if kind != "codex" or not learning or learning_identity != "codex_desktop":
            raise ValueError("桌面身份检查只适用于启用了自动提炼的 Codex")
        bound = root if codex_home is None else Path(codex_home).expanduser()
        if not bound.is_absolute():
            raise ValueError("请用绝对路径指定 CODEX_HOME")
        settings.update(learning_identity="codex_desktop", codex_home=str(bound.resolve()))
    if learning:
        if learning is not True or startup or kind not in ("codex", "hermes"):
            raise ValueError("自动提炼仅支持独立的 Codex 或 Hermes 配置，不能与只读基础包共用")
        if kind == "codex":
            requested = cwd if isinstance(cwd, (list, tuple)) else [cwd]
            if not requested or any(not p or not str(p).strip() for p in requested):
                raise ValueError("Codex 自动提炼需显式指定 --cwd 项目目录")
        settings["learning"] = True
    if kind == "hermes" and source.platform_authors != {}:
        if not isinstance(source.platform_authors, dict) or any(
            not k.strip() or type(v) not in (str, int) or not str(v).strip()
            for k, v in source.platform_authors.items()
        ):
            raise ValueError("请检查平台与已核实的作者绑定")
        settings["platform_authors"] = source.platform_authors
    if startup:
        requested = cwd if isinstance(cwd, (list, tuple)) else [cwd]
        if (
            startup is not True or kind != "codex" or settings["capture"] != "off"
            or len(requested) != 1 or not requested[0] or not str(requested[0]).strip()
        ):
            raise ValueError("新会话基础包仅支持 Codex 单个 --cwd 和 --capture off")
        settings["startup"] = True
    if kind == "mcp" and (offline_queue or capture not in (None, "off")):
        raise ValueError("MCP 按工具调用工作，不使用自动采集和离线队列")
    if kind == "mcp":
        settings["capture"] = "off"
    if cwd:
        from adapters.codex_hook import workspace

        hermes_scope = kind == "hermes" and learning and settings["capture"] == "off"
        if kind != "codex" and not hermes_scope:
            raise ValueError("项目目录仅适用于 Codex 或已启用学习且 --capture off 的 Hermes")
        requested = cwd if isinstance(cwd, (list, tuple)) else [cwd]
        if hermes_scope and any(not p or not Path(p).expanduser().is_absolute() for p in requested):
            raise ValueError("请使用明确授权的项目绝对路径")
        try:
            roots = list(dict.fromkeys(str(workspace(Path(p).expanduser())) for p in requested))
        except (OSError, RuntimeError) as exc:
            raise ValueError("请检查项目目录是否存在") from exc
        if hermes_scope:
            settings["cwds"] = roots
        elif len(roots) == 1:
            settings["cwd"] = roots[0]
        elif settings["capture"] == "off":
            settings["cwds"] = roots
        else:
            raise ValueError("同一凭证绑定多个工作区时需使用 --capture off")
    elif kind == "codex" and settings["capture"] != "off":
        raise ValueError("Codex 采集需用 --cwd 限定项目目录")
    if offline_queue is None:
        offline_queue = source.queue_enabled and kind != "mcp"
    if offline_queue:
        if settings["capture"] == "off":
            raise ValueError("离线队列只对启用采集的连接器可用")
        settings["offline_queue"] = True
    if author_id is None:
        author_id = source.author
    if author_id is not None:
        if kind not in ("hermes", "bridge") or type(author_id) not in (str, int) or not str(author_id).strip():
            raise ValueError("Hermes 与 JSONL 事件桥可绑定非空作者标识")
        settings["author_id"] = str(author_id)
    cfg = root / "recall.json"
    py = sys.executable
    args = [str(BASE / "adapters/mcp_stdio.py"), "--config", str(cfg)]
    toml = "[mcp_servers.recall]\ncommand = " + json.dumps(py) + "\nargs = " + json.dumps(args) + "\n"
    if settings.get("allow_consult"):
        toml += "tool_timeout_sec = 100\n"
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        with cfg.open("x") as fp:
            os.fchmod(fp.fileno(), 0o600)
            json.dump(settings, fp)
        if kind == "hermes":
            shutil.copytree(
                BASE / "adapters/recall",
                root / "plugins/recall",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            (root / "config.yaml").write_text("memory:\n  provider: recall\n")
        elif kind == "codex":
            (root / "config.toml").write_text(toml)
            if cwd:
                hook = {
                    "type": "command",
                    "command": shlex.join([py, "-I", "-B", "-S", str(BASE / "adapters/codex_hook.py"), str(cfg)]),
                    "timeout": 8,
                }
                hooks = {"UserPromptSubmit": [{"hooks": [hook]}]}
                if startup:
                    start = dict(hook, command=hook["command"] + " --startup")
                    hooks["SessionStart"] = [{"matcher": "^startup$", "hooks": [start]}]
                if learning:
                    hooks["Stop"] = [{"hooks": [dict(hook, timeout=3)]}]
                    hooks["SessionEnd"] = [{"matcher": "^other$", "hooks": [dict(hook, timeout=3)]}]
                (root / "hooks.json").write_text(json.dumps({"hooks": hooks}, indent=2))
        elif kind == "bridge":
            (root / "bridge.json").write_text(
                json.dumps(
                    {
                        "protocol": "recall-events/1",
                        "command": py,
                        "args": [str(BASE / "adapters/bridge.py"), "--config", str(cfg)],
                        "events": [
                            "capabilities",
                            "before_turn",
                            "after_turn",
                            "classify",
                            "flush",
                            "project_event",
                            "propose_project",
                            "dossier",
                            "handoff",
                            "ask",
                            *(["consult"] if settings.get("allow_consult") else []),
                        ],
                    },
                    indent=2,
                )
            )
        else:
            # Mergeable snippets carry only command paths. Existing providers remain selected.
            (root / "hermes-mcp.yaml").write_text(
                "mcp_servers:\n  recall:\n    command: "
                + json.dumps(py)
                + "\n    args: "
                + json.dumps(args)
                + "\n"
            )
            (root / "codex-mcp.toml").write_text(toml)
            (root / "mcp.json").write_text(
                json.dumps({"mcpServers": {"recall": {"command": py, "args": args}}}, indent=2)
            )
    except BaseException:
        shutil.rmtree(root)
        raise
    return root


async def doctor(path):
    """Verify REST and both MCP transports without querying or changing user content."""
    import httpx
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client

    path = Path(path).expanduser().resolve()
    api = Recall(path)
    rights = check_grants(api)
    expected = {"recall_read", "recall_search", "recall_capabilities"}
    expected.update({"recall_handoff", "recall_ask"}.intersection(rights.get("tools", [])))
    if rights["access"] == "write":
        expected.add("recall_propose")
        if "recall_propose_project" in rights.get("tools", []):
            expected.add("recall_propose_project")

    consult = api.allow_consult and rights.get("private") is True
    if consult:
        expected.add("recall_consult")

    async def inspect(read, write):
        async with ClientSession(read, write) as client:
            info = await client.initialize()
            tools = {t.name for t in (await client.list_tools()).tools}
            if ("recall_consult" in tools) != consult or not expected.issubset(tools) or (
                tools & {"recall_propose", "recall_propose_project"} and rights["access"] != "write"
            ):
                raise ValueError("MCP 工具权限与 HTTP 授权不一致")
            r = await client.call_tool("recall_capabilities", arguments={})
            if r.isError or json.loads(r.content[0].text) != rights:
                raise ValueError("授权信息不一致")
            return {"version": info.protocolVersion, "tools": sorted(tools)}

    async with asyncio.timeout(18):
        command = StdioServerParameters(
            command=sys.executable,
            args=["-B", str(BASE / "adapters/mcp_stdio.py"), "--config", str(path)],
        )
        async with stdio_client(command) as (read, write):
            stdio = await inspect(read, write)
        async with httpx.AsyncClient(
            headers={"Authorization": "Bearer " + api.token,
                     **({"X-Recall-Consult": "1"} if consult else {})},
            trust_env=False, follow_redirects=False
        ) as http:
            async with streamable_http_client(api.url + "/mcp", http_client=http) as (read, write, _):
                stream = await inspect(read, write)
    return {"rest": rights, "stdio": stdio, "streamable-http": stream}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=(*KINDS, "doctor", "codex-check"))
    parser.add_argument("--config")
    parser.add_argument("--out")
    parser.add_argument("--cwd", action="append")
    parser.add_argument("--capture", choices=CAPTURE)
    parser.add_argument("--startup", action="store_true", help="仅为单个只读 Codex 项目生成新会话基础包钩子")
    parser.add_argument("--learning", action="store_true", help="为指定 Codex 项目或独立 Hermes 配置启用增量提炼")
    parser.add_argument("--learning-identity", choices=("codex_desktop",))
    parser.add_argument("--codex-home", help="桌面身份检查所绑定的绝对路径，默认使用新配置目录")
    parser.add_argument("--offline-queue", action="store_true", default=None)
    parser.add_argument("--author-id")
    parser.add_argument("--allow-consult", action=argparse.BooleanOptionalAction, default=None)
    a = parser.parse_args()
    if a.startup and a.kind != "codex":
        parser.error("--startup 只适用于 codex")
    if (a.learning_identity or a.codex_home) and a.kind != "codex":
        parser.error("桌面身份检查只适用于 codex")
    if a.learning and a.kind not in ("codex", "hermes"):
        parser.error("--learning 只适用于 codex 或 hermes")
    if a.kind == "codex-check":
        from adapters.codex_check import check

        try:
            reports = [asyncio.run(check(cwd, a.config)) for cwd in (a.cwd or [Path.cwd()])]
        except Exception:
            parser.error("无法读取 Codex 钩子状态，请检查目录、配置或 app-server 版本")
        print(json.dumps(reports, ensure_ascii=False, indent=2))
        return
    if not a.config:
        parser.error("需要 --config 指向私有配置")
    if a.kind == "doctor":
        try:
            print(json.dumps(asyncio.run(doctor(a.config)), ensure_ascii=False, indent=2))
        except Exception:
            parser.error("连接检查未通过，请检查服务、权限、凭证或协议版本")
        return
    if not a.out:
        parser.error("需要 --out 指向未使用的目录")
    try:
        print(
            provision(
                a.out,
                a.config,
                a.kind,
                a.cwd,
                capture=a.capture,
                offline_queue=a.offline_queue,
                author_id=a.author_id,
                allow_consult=a.allow_consult,
                startup=a.startup,
                learning=a.learning,
                learning_identity=("codex_desktop" if a.learning and a.kind == "codex" else a.learning_identity),
                codex_home=a.codex_home,
            )
        )
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
