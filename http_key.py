"""One encrypted, revocable operator credential. This module is never a web route."""

import json
import os
import re
import subprocess
import sys

from deploy_config import remote_setup, ssh_host

from local_keys import identity
from memory import Store, digest
from vault import Vault, exclusive, read_private, secure_dir

LABEL = "Recall HTTP API"
FORMAT = re.compile(rb"rka_[a-zA-Z0-9_-]{44}")


def check_token(store, vault, record):
    if set(record) != {"id", "ref"} or not re.fullmatch(r"[a-f0-9]{32}", record["id"]):
        raise PermissionError()
    # The native copier may only read the active, designated network key for this operator.
    owner, project = identity(vault.root)
    with store.db() as db:
        if not db.execute(
            """SELECT 1 FROM clients JOIN network_grants ON id=client_id
                WHERE id=? AND user=? AND project=? AND client=? AND access='write' AND private=1 AND auto=0""",
            (record["id"], owner, project, LABEL),
        ).fetchone():
            raise PermissionError()
    info, key = vault._open(record["ref"])
    if not FORMAT.fullmatch(key) or info != {"owner": owner, "project": project, "locked": False}:
        raise PermissionError()
    actor = store.auth(key.decode("ascii"), network=True)
    if actor["id"] != record["id"] or actor["access"] != "write" or actor["auto"]:
        raise PermissionError()
    return key


def operator_key(vault, create=False):
    root = vault.root
    path = root / "config" / "http-client.json"
    data = secure_dir(root / "data")
    if not (data / "recall.sqlite").is_file():
        raise FileNotFoundError()
    store = Store(data, None)
    if path.exists() or not create:
        return check_token(store, vault, json.loads(read_private(path)))
    owner, project = identity(root)
    key = store.issue(owner, project, LABEL, "write", True, False, network=True, register=False)
    try:
        uid = store.auth(key, network=True)["id"]
        ref = vault.seal(owner, project, key.encode())
        record = dict(id=uid, ref="recall-key://" + ref.stem)
        verified = check_token(store, vault, record)
        exclusive(path, json.dumps(record).encode())
        return verified
    except Exception:
        with store.db(True) as db:
            db.execute("DELETE FROM clients WHERE hash=?", (digest(key),))
        raise


def clipboard():
    """No key in command arguments, subprocess environment, terminal output, files or chat."""
    ssh_host()
    script = 'display dialog "将个人读写 API 密钥复制到剪贴板？请仅粘贴到可信客户端，留意剪贴板历史与跨设备同步。" buttons {"取消","复制密钥"} default button "复制密钥" cancel button "取消"'
    response = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True)
    if response.returncode:
        print("已取消，剪贴板未修改。")
        return
    result = subprocess.run(
        [
            "/usr/bin/ssh",
            "-T",
            "-S",
            "none",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=yes",
            ssh_host(),
            remote_setup() + "exec ./runtime/bin/python -EsB ./current/http_key.py --native-pipe",
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=18,
        check=True,
    )
    if not FORMAT.fullmatch(result.stdout):
        raise ValueError()
    subprocess.run(["/usr/bin/pbcopy"], input=result.stdout, capture_output=True, check=True, timeout=5)
    print("个人 HTTP API 密钥已复制。使用后请覆盖剪贴板。")


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["--native-pipe"] and not sys.stdout.isatty() and not sys.stdin.isatty():
        sys.stdout.buffer.write(operator_key(Vault()))
        return
    if sys.argv[1:] == ["--init"]:
        operator_key(Vault(), create=True)
        print("个人 API 密钥已加密登记，关闭自动共享。")
        return
    if sys.argv[1:] == ["--check"]:
        operator_key(Vault())
        print("已验证专用接入密钥和项目授权。")
        return
    if sys.argv[1:] == ["copy"]:
        clipboard()
        return
    raise ValueError()


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit(
            "未能读取指定的 HTTP 接入密钥。请检查 SSH 连接和授权状态。已撤销的凭证须从 Studio 另行签发。"
        )
