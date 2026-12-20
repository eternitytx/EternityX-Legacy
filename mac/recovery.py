"""Manage only Recall's per-user login and process recovery job."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

LABEL = "org.recallstudio.beta.recovery"


def definition(home):
    root = Path(os.environ.get("RECALL_PROFILE", home / "Library/Application Support/Recall Beta"))
    if not root.is_absolute() or root == Path("/"):
        raise ValueError("请将 RECALL_PROFILE 设置为独立的个人目录")
    return plistlib.dumps(
        dict(
            Label=LABEL,
            EnvironmentVariables={"RECALL_PROFILE": str(root)},
            ProgramArguments=[str(root / "Recall/current/mac/service"), "ensure"],
            RunAtLoad=True,
            StartInterval=60,
            AbandonProcessGroup=True,
            # The detached server inherits this job's scheduling class.
            # Interactive API requests must not inherit background throttling.
            ProcessType="Standard",
        )
    )


def manage(action, home):
    target = home / f"Library/LaunchAgents/{LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    job = f"{domain}/{LABEL}"
    data = definition(home)
    if target.is_symlink() or (target.exists() and target.read_bytes() != data):
        raise ValueError("检测到不同的启动项，已保留原文件")
    active = subprocess.run(["launchctl", "print", job], capture_output=True).returncode == 0
    if active and not target.exists():
        raise ValueError("同名启动项已被占用")
    if action == "remove":
        if active:
            subprocess.run(["launchctl", "bootout", job], check=True)
        target.unlink(missing_ok=True)
    elif action == "install" and not active:
        target.parent.mkdir(exist_ok=True, parents=True)
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(data)
        subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)


if __name__ == "__main__":
    if sys.argv[1:] not in (["install"], ["remove"]):
        sys.exit("recovery.py install | remove")
    os.umask(0o077)
    manage(sys.argv[1], Path.home())
