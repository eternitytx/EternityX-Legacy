"""Exercise the production UI, decoder, retrieval and job queue with isolated data."""

import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import uvicorn
import agent_models as models
from agent_browser import populate
from image_features import available
import keeper
from memory import Encoder, Store
from recall import app_for
from test_agent_pipeline import PROVIDERS
from test_image_library import fixture


def run(model, evidence, cases):
    if not available():
        raise RuntimeError("Build mac/Vision.swift and set RECALL_IMAGE_HELPER first")
    evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoder = Encoder(model)
    for case in cases.split(","):
        theme, mode, width = case.split("-")
        with (
            tempfile.TemporaryDirectory() as directory,
            socket.socket() as sock,
            patch.object(models, "describe_image", return_value=fixture()) as index,
            patch.object(
                models,
                "question_image",
                return_value=models.Reply(
                    dict(answer="柚子店销量最高。78 − 54 = 24 台。", sensitive=False),
                    dict(input_tokens=362, output_tokens=68, total_tokens=430),
                    models.VERSIONS["flash"][-1],
                ),
            ) as question,
        ):
            store = Store(directory, encoder)
            token = populate(store, theme, mode)
            owner = store.auth(token)
            read = store.issue(owner["user"], owner["project"], "Demo", "read", True)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            app = app_for(store, port, agent_providers=PROVIDERS)
            server = uvicorn.Server(
                uvicorn.Config(
                    app, host="127.0.0.1", port=port, access_log=False, log_level="error"
                )
            )
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if time.monotonic() > deadline:
                        raise RuntimeError("startup timeout")
                    time.sleep(0.05)
                env = dict(
                    os.environ, IMAGE_PORT=str(port), IMAGE_OUTPUT=str(evidence), IMAGE_CASE=case
                )
                subprocess.run(
                    ["node", str(ROOT / "tests/images_live.cjs")],
                    env=env,
                    input=token + "\n" + read,
                    text=True,
                    check=True,
                    timeout=90,
                )
                assert index.call_count == question.call_count == 1
                with store.db() as db:
                    assert db.execute("SELECT count(*) FROM pictures").fetchone()[0] == 0
                    assert {
                        r["goal"]
                        for r in keeper.report(db, (owner["project"], owner["user"]))["rows"]
                    } == {"图片识别", "图片问答"}
            finally:
                server.should_exit = True
                thread.join(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--cases", default="a-dark-1440,b-light-390,b-light-1440,a-dark-390")
    args = parser.parse_args()
    run(args.model, args.evidence, args.cases)
