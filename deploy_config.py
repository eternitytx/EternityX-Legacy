"""Explicit client destinations. No credentials or default network host."""

import os
import re
import shlex
import sys

DEFAULT_REMOTE_PROFILE = "~/Library/Application Support/Recall Beta"


def studio_origin(value=None):
    if value is None:
        value = os.environ.get("RECALL_STUDIO_ORIGIN", "")
    match = re.fullmatch(r"https://([a-z0-9.-]{1,253})(?::([1-9][0-9]{0,4}))?", value)
    if (not match or int(match[2] or "443") > 65535 or
            not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in match[1].split("."))):
        raise ValueError("请设置 RECALL_STUDIO_ORIGIN，使用 https://小写域名[:端口]，不要附带路径。")
    return value


def ssh_host(value=None):
    if value is None:
        value = os.environ.get("RECALL_SSH_HOST", "")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,252}", value):
        raise ValueError("请用 RECALL_SSH_HOST 指定已核验过主机密钥的 SSH 别名或主机名。")
    return value


def remote_setup():
    """POSIX shell prefix for the optional versioned SSH installation."""
    value = os.environ.get("RECALL_REMOTE_PROFILE", DEFAULT_REMOTE_PROFILE)
    if (not value.isprintable() or ".." in value.split("/") or value == "/"
            or not (value == "~" or value.startswith(("~/", "/")))):
        raise ValueError("RECALL_REMOTE_PROFILE 需要绝对路径或以 ~/ 开头的路径。")
    if value.startswith("~"):
        profile = '"$HOME"' + shlex.quote(value[1:])
    else:
        profile = shlex.quote(value)
    return (f"export RECALL_PROFILE={profile} && "
            'export RECALL_FILE_GUARD="$RECALL_PROFILE/.recall-keys/reject" && '
            'cd "$RECALL_PROFILE/Recall" && ')


if __name__ == "__main__":
    try:
        print({"origin": studio_origin, "host": ssh_host, "remote": remote_setup}[sys.argv[1]]())
    except (IndexError, KeyError, ValueError) as error:
        sys.exit(str(error))
