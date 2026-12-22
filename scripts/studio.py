"""Create a short-lived Studio link only on explicit operator request."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ["RECALL_PORT"])


def healthy(instance=None):
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        if response.status != 200:
            return False
        info = json.loads(response.read(65536))
        return (
            isinstance(info, dict)
            and info.get("service") == "Recall"
            and isinstance(info.get("dimensions"), int)
            and info["dimensions"] > 0
            and (instance is None or info.get("instance") == instance)
        )
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def studio(*, launch=False):
    command = [sys.executable, "-B", str(ROOT / "recall.py")]
    if launch:
        subprocess.run(command + ["open"], check=True)
    else:
        ticket = subprocess.check_output(command + ["ticket"], text=True).strip()
        print("仅限本人使用，链接两分钟内有效，使用一次即失效。请勿转发。")
        print(f"http://127.0.0.1:{PORT}/#{ticket}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--health"]:
        sys.exit(0 if healthy() else 1)
    if not healthy():
        raise SystemExit("EternityX 还未就绪，请先检查服务状态。")
    studio()
