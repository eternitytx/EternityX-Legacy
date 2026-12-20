"""Native hidden input on the Mac in front of the user. Send only over the existing SSH pipe."""

import json
import os
import re
import subprocess
import sys

from deploy_config import remote_setup, ssh_host

from vault import Vault, check_value, prompt, read_private, secure_dir
from memory import Store, digest, stamp, secret
from datetime import datetime
from sealed_import import marker
import library


def identity(root):
    cfg = json.loads(read_private(root / "config" / "studio.json"))
    if set(cfg) != {"user", "project"} or not all(
        isinstance(k, str) and re.fullmatch(r"[\w. @-]{1,64}", k) for k in cfg.values()
    ):
        raise ValueError("请检查本机账户范围")
    return cfg["user"], cfg["project"]


def add_reference(vault, label, value):
    """Only the operator's selected local identity can own an entry created here."""
    check_value(value)
    if (
        not isinstance(label, str)
        or not re.fullmatch(r"[\w. @()（）·_-]{1,56}", label)
        or not label.strip()
        or value in label.encode()
        or secret(label)
    ):
        raise ValueError("请使用不含凭据的简短服务名")
    root = vault.root
    owner, project = identity(root)
    dest = secure_dir(root / "data")
    if not (dest / "recall.sqlite").is_file():
        raise PermissionError("本地记忆库尚未就绪")
    store = Store(dest, None)
    with store.db(True) as db:
        if not db.execute(
            "SELECT 1 FROM members WHERE user=? AND project=? AND role='owner'", (owner, project)
        ).fetchone():
            raise PermissionError("请检查个人项目归属")
        filename = vault.seal(owner, project, value)
        ref = "recall-key://" + filename.stem
        # Do not create another item if an existing imported document already references this value.
        if db.execute(
            """SELECT 1 FROM sources WHERE project=? AND owner=? AND scope='private' AND lane='library'
                         AND (instr(body,?) OR instr(title,?))""",
            (project, owner, ref, ref),
        ).fetchone():
            return ref
        now = stamp()
        fingerprint = digest("local/" + ref)
        row = dict(
            id=fingerprint[:32],
            key_id=fingerprint,
            source_hash=digest(ref),
            uri="local://vault/" + filename.stem,
            hosts=json.dumps(["Recall"]),
            source_date=datetime.now().date().isoformat(),
            modified=now,
            project=project,
            owner=owner,
            scope="private",
            category="密钥引用",
            lane="library",
            title=label.strip(),
            body=marker(filename.stem),
            note_id="",
            canonical="",
            flags=json.dumps(["本人添加", "密钥独立加密"], ensure_ascii=False),
            imported=now,
        )
        columns = ",".join(row.keys())
        placeholders = ",".join(":" + key for key in row)
        db.execute("INSERT INTO sources (" + columns + ") VALUES (" + placeholders + ")", row)
        library.index(db, row)
    return ref


def ask():
    label = (
        subprocess.run(
            [
                "/usr/bin/osascript",
                "-e",
                'text returned of (display dialog "这份密钥用于哪个服务？这里只填写名称。" default answer "" buttons {"取消","继续"} default button "继续" cancel button "取消")',
            ],
            check=True,
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        .stdout.decode()
        .strip()
    )
    if not re.fullmatch(r"[\w. @()（）·_-]{1,56}", label) or secret(label):
        raise ValueError("请输入简短、不含密钥的服务名")
    value = prompt(True)
    check_value(value)
    return json.dumps([label, value.decode()]).encode()


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["--receive"]:
        if sys.stdin.isatty():
            raise PermissionError()
        label, raw = json.loads(sys.stdin.buffer.read(32768))
        print(add_reference(Vault(), label, raw.encode()))
        return
    if len(sys.argv) != 1:
        raise ValueError()
    reply = subprocess.run(
        [
            "/usr/bin/ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=8",
            "-S",
            "none",
            "-o", "StrictHostKeyChecking=yes",
            ssh_host(),
            remote_setup() + "exec ./bin/recall-key-save",
        ],
        input=ask(),
        capture_output=True,
        timeout=25,
        check=True,
    )
    ref = reply.stdout.decode().strip()
    if not re.fullmatch("recall-key://[a-f0-9]{32}", ref):
        raise RuntimeError()
    print("已加密保存。可在个人资料库的「密钥引用」中找到。")
    print(ref)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("已取消或未能确认保存结果，请检查输入、连接与资料库。")
