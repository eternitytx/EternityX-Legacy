"""Subprocess helper for the isolated installed-host test. No model turns."""

import json
import os
import subprocess
import sys

TOOL = "recall_propose_project"


def codex(args):
    with subprocess.Popen(["codex", "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as proc:
        seq = 0

        def rpc(method, params, notify=False):
            nonlocal seq
            seq += 1
            msg = dict(jsonrpc="2.0", method=method, params=params)
            if not notify:
                msg["id"] = seq
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if not notify:
                for line in proc.stdout:
                    reply = json.loads(line)
                    if reply.get("id") == seq:
                        return reply["result"]
                raise RuntimeError("Codex disconnected")

        try:
            rpc("initialize", dict(clientInfo=dict(name="recall_test", version="1"),
                                   capabilities=dict(experimentalApi=True)))
            rpc("initialized", {}, True)
            thread = rpc("thread/start", dict(cwd=os.getcwd(), ephemeral=True,
                                              approvalPolicy="never", sandbox="read-only"))["thread"]["id"]
            inventory = rpc("mcpServerStatus/list", dict(threadId=thread, serverName="recall"))
            assert TOOL in inventory["data"][0]["tools"]
            def call(name, payload):
                result = rpc("mcpServer/tool/call", dict(threadId=thread, server="recall",
                                                         tool=name, arguments=payload))
                assert not result.get("isError")
                return json.loads(result["content"][0]["text"])

            if os.environ.get("RECALL_TEST_CONTINUE") == "1":
                assert TOOL == "recall_propose_project"
                handoff = call("recall_handoff", dict(topic=args["topic"], branch=args["branch"]))
                request, = handoff["items"]
                assert request["stage"] == "proposed" and request["client"] == "Hermes"
                assert request["evidence"].startswith("需求编号 RH-")
                assert "注明需求编号" in request["excerpt"]
                args = dict(args, evidence=args["evidence"] + "，" + request["evidence"])
            return call(TOOL, args)
        finally:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()


def hermes(args):
    from agent.memory_manager import MemoryManager
    from plugins.memory import load_memory_provider

    p = load_memory_provider("recall", register_skills=False)
    manager = MemoryManager()
    manager.add_provider(p)
    manager.initialize_all("fixture", hermes_home=os.environ["HERMES_HOME"],
                           platform="cli", agent_context="primary")
    try:
        manager.on_turn_start(1, "隔离草稿")
        assert TOOL in {t["name"] for t in manager.get_all_tool_schemas()}
        assert manager.has_tool(TOOL), "not registered in Hermes dispatch"
        return json.loads(manager.handle_tool_call(TOOL, args, session_id="fixture"))
    finally:
        manager.shutdown_all()


if __name__ in ("__main__", "<run_path>"):
    request = json.load(sys.stdin)
    if request.get("target") == "images":
        TOOL = "recall_search"
        expected = request.pop("expected_images")
    elif "query" in request:
        TOOL = "recall_consult" if "consent" in request else "recall_ask"
    host = hermes if "HERMES_HOME" in os.environ else codex
    receipt = host(request)
    if TOOL == "recall_search":
        assert receipt == {"items": expected}
    elif TOOL in ("recall_ask", "recall_consult"):
        expected = "每周五" if request["query"] == "样本复核" else "周三"
        assert expected in receipt["answer"]
        assert receipt["sources"][0]["branch"] == request.get("branch", "")
    else:
        assert receipt["scope"] == "private" and receipt["status"] == "draft"
    print(host.__name__, TOOL, "OK")
