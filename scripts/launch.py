"""Run the local macOS service in the foreground and open the matching Studio."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

import prepare_model
from studio import healthy, PORT, ROOT, studio


def main():
    os.umask(0o077)
    profile = Path(os.environ["RECALL_PROFILE"])
    if not 1024 <= PORT <= 65535:
        raise SystemExit("端口需要在 1024 到 65535 之间。")
    with (profile / "startup.lock").open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.seek(0)
            instance = lock.read().strip()
            if instance and healthy(instance):
                os.environ["RECALL_INSTANCE"] = instance
                studio(launch=True)
                return
            raise SystemExit("此资料目录正在使用中，请查看首次启动的终端窗口。")
        instance = secrets.token_hex(16)
        os.environ["RECALL_INSTANCE"] = instance
        lock.truncate(0)
        lock.write(instance)
        lock.flush()
        prepare_model.main()
        print("启动 EternityX，按 Control-C 停止。", flush=True)
        command = [sys.executable, "-B", str(ROOT / "recall.py"), "serve"]
        service = subprocess.Popen(command, pass_fds=(lock.fileno(),))
        try:
            for _ in range(240):
                if service.poll() is not None:
                    raise SystemExit(f"启动失败，请查看上方信息，确认本机端口 {PORT} 可用。")
                if healthy(instance):
                    break
                time.sleep(0.25)
            else:
                raise SystemExit("本次 EternityX 启动超时。")
            print("正在打开 Studio。若需重新打开，请再次运行 Start Recall.command。", flush=True)
            studio(launch=True)
            sys.exit(service.wait())
        except KeyboardInterrupt:
            print("\n正在停止 EternityX。")
        finally:
            if service.poll() is None:
                service.terminate()
                service.wait()


if __name__ == "__main__":
    main()
