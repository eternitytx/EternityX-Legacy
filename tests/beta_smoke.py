"""Exercise an extracted source tree on loopback, using only a disposable profile."""
from contextlib import contextmanager
import json
import os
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
from adapters import Recall
from scripts.prepare_model import verify


@contextmanager
def running(env, client):
    instance = secrets.token_hex(16)
    server = subprocess.Popen([sys.executable, "-B", "recall.py", "serve"],
                              cwd=ROOT, env=dict(env, RECALL_INSTANCE=instance))
    try:
        for _ in range(300):
            if server.poll() is not None:
                raise RuntimeError("Local test service exited")
            try:
                response = client.get("/health")
            except httpx.ConnectError:
                time.sleep(0.1)
                continue
            health = response.raise_for_status().json()
            if health["instance"] != instance or health["dimensions"] <= 0:
                raise RuntimeError("Unexpected instance")
            break
        else:
            raise TimeoutError("Local test service timed out")
        yield health
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def smoke(home, model):
    verify(model)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(PATH=os.defpath, HOME=str(home), RECALL_PROFILE=str(home / "Test profile"),
               RECALL_PORT=str(port), RECALL_MODEL=str(model), RECALL_OWNER="test-owner",
               RECALL_PROJECT="Sample", PYTHONDONTWRITEBYTECODE="1")

    def cli(*args):
        return subprocess.check_output([sys.executable, "-B", "recall.py", *args],
                                       cwd=ROOT, env=env, text=True).strip()

    with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=12) as client:
        with running(env, client) as health:
            assert "EternityX Studio" in client.get("/").raise_for_status().text
            ticket = dict(ticket=cli("ticket"))
            session = client.post("/v1/login", json=ticket).raise_for_status().json()
            assert client.post("/v1/login", json=ticket).status_code in (401, 403)
            auth = {"Authorization": "Bearer " + session["token"]}
            note = dict(title="松林项目", body="验收安排在每周四上午", scope="private")
            first = client.post("/v1/memories", json=note, headers=auth).raise_for_status().json()
            note.update(id=first["id"], body="验收安排在每周五上午", revision=first["revision"])
            second = client.post("/v1/memories", json=note, headers=auth).raise_for_status().json()
            assert second["revision"] == first["revision"] + 1
            for user in ("test-owner", "other"):
                cli("issue", "--private", "--user", user, "--out", str(home / user))
        env.update(RECALL_OWNER="other", RECALL_PROJECT="Other")
        with running(env, client):
            cfg = json.loads((home / "Test profile/Recall/config/studio.json").read_text())
            assert cfg == {"user": "test-owner", "project": "Sample"}
            reader = Recall(home / "test-owner")
            hits = reader.search("松林项目什么时候验收")
            assert hits and hits[0]["id"] == first["id"]
            assert reader.read(first["id"])["body"] == note["body"]
            assert Recall(home / "other").search("松林项目") == []
        print("OK", health["version"], health["dimensions"], "dimensions, revision", second["revision"])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("python -B tests/beta_smoke.py /path/to/bge-small-zh-v1.5-f16.gguf")
    with tempfile.TemporaryDirectory() as tmp:
        smoke(Path(tmp).resolve(), Path(sys.argv[1]).resolve())
