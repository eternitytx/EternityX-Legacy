"""A real two-socket fixture, temporary data only. No calls to an external provider."""

import argparse
import asyncio
import json
import os
from ipaddress import IPv4Network
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from http_api import Network, serve
from memory import Store
from recall import app_for
from test_store import Stub
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def serve_lab(home, local, port):
    store = Store(home, Stub())
    network = Network("127.0.0.1", port, (IPv4Network("127.0.0.0/8"),))
    serve(app_for(store, local, network), store, local, network)


async def mcp(url, key, header):
    headers = {header: ("Bearer " if header == "Authorization" else "") + key}
    async with httpx.AsyncClient(headers=headers, trust_env=False) as session:
        async with streamable_http_client(url + "/mcp", http_client=session) as (read, write, _):
            async with ClientSession(read, write) as client:
                await client.initialize()
                names = {tool.name for tool in (await client.list_tools()).tools}
                assert names == {
                    "recall_search",
                    "recall_handoff",
                    "recall_ask",
                    "recall_capabilities",
                    "recall_read",
                    "recall_propose",
                    "recall_propose_project",
                }
                response = await client.call_tool("recall_search", arguments=dict(query="测试项目"))
                assert (
                    not response.isError
                    and json.loads(response.content[0].text)["items"][0]["body"] == "隔离测试示例"
                )


def run(home, evidence):
    with socket.socket() as a, socket.socket() as b:
        a.bind(("127.0.0.1", 0))
        b.bind(("127.0.0.1", 0))
        local, port = a.getsockname()[1], b.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    origin = f"http://127.0.0.1:{local}"
    proc = subprocess.Popen(
        [sys.executable, "-B", __file__, "--fixture", str(home), str(local), str(port)], cwd=ROOT
    )
    try:
        with httpx.Client(trust_env=False, timeout=6) as client:
            for i in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("fixture exited")
                try:
                    if client.get(origin + "/health").status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.10)
            else:
                raise RuntimeError("fixture unavailable")
            assert client.get(url + "/health").json() == {"status": "ok"}
            assert client.get(url + "/").status_code == 404
            store = Store(home, None)
            limited = store.issue("demo", "project", "This device", "read", True)
            key = store.issue("demo", "project", "Personal API", "write", True, network=True)
            assert (
                client.get(url + "/v1/capabilities", headers={"X-API-Key": limited}).status_code == 401
            )
            headers = {"X-API-Key": key, "Host": "api.example.test", "X-Forwarded-Proto": "https"}
            assert client.get(url + "/v1/capabilities", headers=headers).json()["network"]
            assert (
                client.get(
                    url + "/v1/studio/state", headers={"Host": f"127.0.0.1:{local}", "X-API-Key": key}
                ).status_code
                == 404
            )
            assert (
                client.get(
                    origin + "/v1/capabilities",
                    headers={"Host": "api.example.test", "Authorization": "Bearer " + key},
                ).status_code
                == 403
            )
            entry = dict(title="测试项目", body="隔离测试示例", event_id=secrets.token_hex(8))
            r = client.post(url + "/v1/memories", headers=headers, json=entry)
            assert r.status_code == 200
            uid = r.json()["id"]
            assert (
                client.get(
                    url + "/v1/memories/" + uid, headers={"Authorization": "Bearer " + key}
                ).json()["body"]
                == entry["body"]
            )
            asyncio.run(mcp(url, key, "Authorization"))
            asyncio.run(mcp(url, key, "X-API-Key"))
            print(
                "Two real listeners, preserved Host, private write, both authorization methods, MCP search and Studio isolation OK",
                flush=True,
            )
            if evidence:
                evidence.mkdir(mode=0o700, parents=True, exist_ok=False)
                env = {
                    **os.environ,
                    "RECALL_DEMO_ORIGIN": origin,
                    "RECALL_DEMO_URL": url,
                    "RECALL_DEMO_HOME": str(home),
                    "RECALL_EVIDENCE": str(evidence),
                }
                subprocess.run(["node", "tests/http_ui.cjs"], cwd=ROOT, env=env, timeout=90, check=True)
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", nargs=3)
    parser.add_argument("--ui", type=Path)
    parser.add_argument("--scratch", type=Path)
    args = parser.parse_args()
    if args.fixture:
        serve_lab(Path(args.fixture[0]), int(args.fixture[1]), int(args.fixture[2]))
    else:
        with tempfile.TemporaryDirectory(dir=args.scratch, prefix="recall-network-") as td:
            run(Path(td).resolve(), args.ui.resolve() if args.ui else None)
