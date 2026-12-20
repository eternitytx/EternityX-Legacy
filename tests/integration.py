"""Run a clean, self-contained integration lab. Pass --installed to include real Codex and Hermes."""

import argparse
import asyncio
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapters.codex_hook import run as codex
from adapters.bridge import Recall, handle
from connect import doctor, provision
from memory import Encoder, Store
from snapshots import backup, restore
from ov_sync import make_record, apply, combine, MINI
from sealed_import import Batch
from vault import Vault


def historical_examples(store, tmp):
    rules = dict(
        spaces={"a": ["owner", "sample"]},
        automatic=["a"],
        namespaces={"author": "a"},
        evidence={},
        named_folders={},
        versions={},
    )
    vault = Vault(tmp, initialize=True)
    batch = Batch(vault)
    items = []
    for i in range(13):
        doc = f"青枫样本第 {i + 1} 期。已保存本次测试的独立资料。"
        if i == 0:
            doc += "连接配置 token = `" + secrets.token_hex(12) + '`。<img src=x onerror="throw 1">'
        label = "样本首轮质检" if i < 10 else "样本质检终审" if i < 12 else "摄影演示"
        items.append(
            make_record(
                f"user/author/memories/events/2026/10/01/{label} {i + 1}.md",
                ("text/markdown", doc),
                rules,
                str(1000000000 * (i + 1)),
                [MINI],
                batch,
            )
        )
    batch.scrub(items)
    rows = combine(items, [], rules)
    assert batch.audit(rows)["references"] == 1
    batch.commit()
    assert apply(store, rows, rules) == len(rows)
    assert batch.verify(store) == 1


def serving(url, instance):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "/health", timeout=1) as r:
            return json.load(r).get("instance") == instance
    except (OSError, ValueError):
        return False


def run_lab(tmp, args):
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("HOME", "USER", "TMPDIR", "PATH", "SHELL", "LANG", "NODE_PATH", "CHROME_PATH")
    }
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = str(sock.getsockname()[1])
    lab = tmp / "data"
    url = "http://127.0.0.1:" + port
    identifier = secrets.token_hex(12)
    env.update(
        RECALL_HOME=str(lab),
        RECALL_PORT=port,
        RECALL_MODEL=str(args.model),
        RECALL_INSTANCE=identifier,
        PYTHONDONTWRITEBYTECODE="1",
    )
    if args.handoff:
        env["RECALL_TEST_HANDOFF"] = "1"
    proc = subprocess.Popen([sys.executable, "-B", "recall.py", "serve"], env=env, cwd=ROOT)

    def launch(cmd, timeout=60):
        subprocess.run(cmd, env=env, cwd=ROOT, check=True, timeout=timeout)

    def py(file, *argv):
        launch([sys.executable, "-B", "tests/" + file, *argv])

    try:
        for _ in range(200):
            if proc.poll() is not None:
                raise RuntimeError("test server stopped")
            if serving(url, identifier):
                break
            time.sleep(0.1)
        else:
            raise RuntimeError("test server timeout")
        store = Store(lab, None)
        historical_examples(store, tmp)
        paths = {}
        for name in ("Reader", "Codex", "Hermes", "Nova"):
            write = name != "Reader"
            key = store.issue("owner", "sample", name, "write" if write else "read", write)
            file = tmp / (name + ".json")
            file.write_text(json.dumps({"url": url, "token": key, "capture": "off"}))
            paths[name] = file
        for name in ("Reader", "Nova"):
            check = asyncio.run(doctor(paths[name]))
            assert check["rest"]["client"] == name
            expected = {"recall_search", "recall_read", "recall_capabilities", "recall_handoff", "recall_ask"}
            if name != "Reader":
                expected.update({"recall_propose", "recall_propose_project"})
            assert set(check["rest"]["tools"]) == expected
            for transport in ("stdio", "streamable-http"):
                assert set(check[transport]["tools"]) == expected
        print("Read/write diagnostics passed", flush=True)
        profile = provision(tmp / "codex-profile", paths["Codex"], "codex", ROOT, capture="explicit")
        plugin = provision(tmp / "hermes-profile", paths["Hermes"], "hermes", capture="explicit")
        if args.handoff:
            from host_handoff import QUERY

            seed = Recall(profile / "recall.json")
            for index, branch in enumerate((QUERY["branch"], "feature/unrelated")):
                saved = seed.submit_project_event(
                    topic=QUERY["topic"], branch=branch, title="桦木回归",
                    body="隔离验证完成", session_id="handoff-lab", event_id=str(index),
                    stage="tested" if not index else "released",
                    evidence=QUERY["focus"], consent=True,
                )
                assert saved["status"] == "active"
        res = codex(
            dict(
                hook_event_name="UserPromptSubmit",
                prompt="记住：青枫排期的演示日期为周三",
                cwd=str(ROOT),
                turn_id="1",
                session_id="lab",
            ),
            profile / "recall.json",
        )
        assert "已保存" in res["systemMessage"]
        if args.installed:
            # Load the installed dependencies first. The test module selects its own data root
            # before importing any host providers. No model request or trust changes.
            boot = f"import sys,runpy;sys.argv=['test',{str(plugin)!r}];runpy.run_path({str(ROOT / 'tests/hermes_host.py')!r},run_name='__main__')"
            launch(["hermes", "--run-module", "timeit", "-n1", "-r1", boot])
            py("codex_host.py", profile)
            side = provision(tmp / "coexist", paths["Reader"], "mcp")
            cfg = side / "config.yaml"
            cfg.write_text("memory:\n  provider: openviking\n" + (side / "hermes-mcp.yaml").read_text())
            before = cfg.read_bytes()
            boot = f"import os,sys;os.environ['HERMES_HOME']={str(side)!r};sys.argv=['hermes','mcp','test','recall'];from hermes_cli.main import main;main()"
            probe = subprocess.run(
                ["hermes", "--run-module", "timeit", "-n1", "-r1", boot],
                env=env,
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )
            assert (
                "recall_search" in probe.stdout
                and "recall_propose" not in probe.stdout
                and cfg.read_bytes() == before
            )
            print(
                "Hermes MCP discovered a read-only server with the existing provider setting retained",
                flush=True,
            )
        else:
            # Exercise the same native client explicitly, without claiming a host test.
            client = Recall(plugin / "recall.json")
            assert "Codex" in client.context("青枫排期")
            client.submit("记住：青枫排期的验收代号为海星九号", "test-session")
            print(
                "Native client only. Real host tests skipped unless --installed is specified.",
                flush=True,
            )
        simple = Recall(paths["Nova"])
        assert simple.capabilities()["access"] == "write"
        document = simple.search("青枫样本", target="library")[0]
        assert "独立资料" in simple.read(document["id"], target="library")["body"]
        assert not Recall(paths["Reader"]).search("青枫样本", target="library")
        assert (
            handle(simple, {"event": "read", "id": document["id"], "target": "library"})["id"]
            == document["id"]
        )
        assert (
            handle(simple, {"event": "search", "query": "青枫样本", "target": "library"})["items"][0][
                "id"
            ]
            == document["id"]
        )
        assert "独立资料" not in simple.context("青枫样本")
        first = simple.search("青枫排期")[0]
        assert simple.read(first["id"])["body"] == first["body"]
        assert simple.classify("迁移前备份", "迁移前先验证备份。", "experience")["scope"] == "private"
        assert (
            simple.propose("独立 Python 客户端", "仅测试一条草稿", event_id="sdk", confirmed=True)[
                "status"
            ]
            == "draft"
        )
        py("generic_host.py", paths["Nova"])
        py("http_mcp.py", paths["Nova"], paths["Reader"])
        bridge = provision(tmp / "events", paths["Nova"], "bridge")
        cmd = json.loads((bridge / "bridge.json").read_text())
        p = subprocess.run(
            [cmd["command"], *cmd["args"]],
            env=env,
            input=json.dumps({"event": "before_turn", "query": "海星九号"}) + "\n",
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        assert "海星九号" in json.loads(p.stdout)["context"]
        assert handle(Recall(paths["Reader"]), {"event": "before_turn", "query": "海星九号"}) == {
            "context": ""
        }
        if args.node:
            launch(["node", "tests/node_host.mjs", paths["Nova"], paths["Reader"]])
        if args.ui:
            target = args.ui.resolve()
            target.mkdir(parents=True, mode=0o700, exist_ok=False)
            env["RECALL_EVIDENCE"] = str(target)
            launch(["node", "tests/studio.cjs"], timeout=120)
            launch(["node", "tests/library.cjs"], timeout=70)
        old = Recall(paths["Nova"]).token
        report = backup(store, tmp / "snapshot")
        model = Encoder(args.model)
        assert report == restore(tmp / "snapshot", tmp / "recovered", model)
        recovered = Store(tmp / "recovered", model)
        try:
            recovered.auth(old)
        except PermissionError:
            pass
        else:
            raise AssertionError("restore retained a credential")
        member = recovered.auth(recovered.issue("owner", "sample", "new", "read", True))
        assert "海星九号" in recovered.context(member, "海星九号")["text"]
        print("Restored, reindexed and re-read with a fresh credential. Integration OK.")
    finally:
        proc.terminate()
        try:
            proc.wait(6)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--installed", action="store_true")
    parser.add_argument("--handoff", action="store_true", help="Requires integrated /v1/handoff")
    parser.add_argument("--node", action="store_true")
    parser.add_argument(
        "--ui", type=Path, help="New screenshot directory. Requires Playwright and installed Chrome."
    )
    a = parser.parse_args()
    if not a.model.is_file():
        parser.error("Supply a local embedding model")
    a.model = a.model.resolve()
    for dep in (["codex", "hermes"] if a.installed else []) + (["node"] if a.node or a.ui else []):
        if not shutil.which(dep):
            parser.error(f"{dep} not on PATH")
    with tempfile.TemporaryDirectory(prefix="recall-it-", dir=a.scratch) as scratch:
        run_lab(Path(scratch).resolve(), a)
