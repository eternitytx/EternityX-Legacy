"""On-device operator enrollment for per-credential local incremental jobs."""

import runtime_config
import argparse
import json
import os
import re
import sqlite3
import stat
import sys
import time
from contextlib import closing
from pathlib import Path

import agent_config
import agent_models
import agent_plans as plans
import keeper_state as keeper
from local_keys import identity
from memory import digest
from vault import secure_dir


def inspect_clients(db, who, ids):
    result = []
    for uid in ids:
        row = db.execute(
            """SELECT c.id,c.client,c.created,c.expires,g.created AS grant_time,
                      p.id AS plan,p.mode,p.minutes,p.binding,p.due,p.runs,p.skipped,
                      (SELECT count(*) FROM agent_inbox WHERE plan=p.id) AS pending
               FROM clients c JOIN network_grants n ON n.client_id=c.id
               LEFT JOIN keeper_grants g ON g.client=c.id AND g.project=c.project AND g.owner=c.user
               LEFT JOIN agent_plans p ON p.client=c.id AND p.project=c.project AND p.owner=c.user
                    AND p.kind='incremental'
               WHERE c.project=? AND c.user=? AND c.id=? AND c.private=1 AND c.access='write'
                    AND c.auto=0 AND (c.expires=0 OR c.expires>?)""",
            (*who, uid, time.time()),
        ).fetchone()
        if not row:
            raise PermissionError("请核对本人有效的私人网络写入凭证，需关闭自动共享。")
        item = dict(row)
        item["consult_granted"] = bool(row["grant_time"])
        item["jobs"] = dict(
            db.execute(
                """SELECT j.state,count(*) FROM agent_jobs j
                   JOIN agent_origins o ON o.job=j.id WHERE j.project=? AND j.owner=? AND o.plan=?
                   GROUP BY j.state""",
                (*who, row["plan"]),
            )
        )
        result.append(item)
    return result


def local_plan(db, who, item):
    cmd = plans.Plan(
        op="plan_preview", kind="incremental", client=item["id"], mode="local", minutes=15
    )
    fp = plans.configure(db, who, cmd, {})["fingerprint"]
    if item["plan"] and (
        item["binding"] != fp or item["mode"] != "local" or item["minutes"] != cmd.minutes
    ):
        raise PermissionError("已有不同增量任务，请到管理页核对，未更改授权。")
    return cmd.model_copy(update={"op": "plan_enable", "fingerprint": fp, "consent": True})


def manage(db, who, providers, args):
    if not db.execute(
        "SELECT 1 FROM members WHERE project=? AND user=? AND role='owner'", who
    ).fetchone():
        raise PermissionError("请核对本机个人空间归属。")
    clients = inspect_clients(db, who, args.ids)
    settings = keeper.settings(db, who, providers)
    if args.action == "status":
        return {"automation": settings, "clients": clients}
    cmds = [local_plan(db, who, item) for item in clients]
    if args.action == "flush":
        advanced = 0
        for item in clients:
            if not item["plan"]:
                raise PermissionError("尚未为指定客户端配置本地增量任务。")
            if item["pending"]:
                # Let the live worker use its configured secret filter, never process
                # note text from a management shell with a different environment.
                advanced += db.execute(
                    "UPDATE agent_plans SET due=0 WHERE id=? AND due>0", (item["plan"],)
                ).rowcount
        if advanced:
            keeper.record(db, who, "本地提炼", f"提前触发 {advanced} 个本地计划。")
        return {"advanced": advanced, "clients": inspect_clients(db, who, args.ids)}

    if args.consult and not args.revoke:
        agent_models.selection(providers, "progressive")
        if not settings["cloud"]:
            raise PermissionError("云端咨询未开启或模型授权已变化，请先在管理页核对。")
    # Bind exact IDs, prior grants, local prompt and model routes. Routine worker
    # progress (due, pending and job counts) does not change the scope of consent.
    scope = {
        "identity": who,
        "operation": "revoke" if args.revoke else "enable",
        "plan": "incremental/local/15",
        "consult": args.consult,
        "providers": keeper.binding(providers) if args.consult and not args.revoke else None,
        "clients": [
            [item[k] for k in ("id", "created", "expires", "plan", "grant_time")]
            + [cmd.fingerprint]
            for item, cmd in zip(clients, cmds)
        ],
    }
    fingerprint = digest(json.dumps(scope, sort_keys=True))
    if args.action == "preview":
        return {
            "operation": scope["operation"],
            "plan": scope["plan"],
            "consult": args.consult,
            "routes": agent_models.describe(providers) if scope["providers"] else None,
            "clients": clients,
            "fingerprint": fingerprint,
        }
    if args.confirm != fingerprint:
        raise PermissionError("确认指纹不匹配，请重新预览。")
    enable = not args.revoke
    for item, cmd in zip(clients, cmds):
        if bool(item["plan"]) != enable:
            if args.revoke:
                plans.configure(db, who, plans.Disable(op="plan_disable", id=item["plan"]), {})
            else:
                plans.configure(db, who, cmd, {})
            keeper.record(
                db,
                who,
                "本地提炼",
                f"{item['id'][:8]} {'停止' if args.revoke else '开启'} 15 分钟私人增量任务。",
            )
        if args.consult and item["consult_granted"] != enable:
            keeper.grant(db, who, providers, item["id"], not args.revoke)
    return {"clients": inspect_clients(db, who, args.ids)}


def run(argv):
    parser = argparse.ArgumentParser(description="本机管理指定客户端的 15 分钟私人增量计划")
    parser.add_argument("action", choices=("preview", "apply", "status", "flush"))
    parser.add_argument("ids", nargs="+", help="网络客户端 ID，禁止传入密钥")
    parser.add_argument("--consult", action="store_true", help="同时管理主动云端咨询许可")
    parser.add_argument("--revoke", action="store_true", help="撤销预览所列范围")
    parser.add_argument("--confirm")
    args = parser.parse_args(argv)
    if (
        len(set(args.ids)) != len(args.ids)
        or any(not re.fullmatch(r"[0-9a-f]{32}", uid) for uid in args.ids)
        or (args.action == "apply") != (args.confirm is not None)
        or (args.action in ("status", "flush") and (args.revoke or args.consult))
    ):
        raise ValueError("请核对操作、客户端编号及确认参数。")
    root = secure_dir(runtime_config.root())
    owner, project = identity(root)
    path = secure_dir(root / "data") / "recall.sqlite"
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
        raise PermissionError("请核对本机数据库。")
    # Even damaged cloud configuration must never prevent revocation.
    providers = (
        agent_config.load() if args.action == "status" or (args.consult and not args.revoke) else {}
    )
    write = args.action in ("apply", "flush")
    uri = path.as_uri() + ("?mode=rw" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=8)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        return manage(db, (project, owner), providers, args)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps(run(sys.argv[1:]), ensure_ascii=False))
    except (ValueError, PermissionError) as exc:
        sys.exit(str(exc))
    except (OSError, sqlite3.Error):
        sys.exit("请检查本机服务、目录与数据库状态。")
