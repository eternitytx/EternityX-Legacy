"""Membership is installation-local. Only a local operator may issue sign-in tickets."""

import re

from memory import stamp
from file_guard import known


def label(v):
    if not re.fullmatch(r"[\w. @-]{1,64}", v) or v.strip() != v or not v or known(v):
        raise ValueError("名称限 1–64 字，不含首尾空格")
    return v


def info(store, actor):
    user, project = actor["user"], actor["project"]
    with store.db() as db:
        spaces = [
            r[0]
            for r in db.execute(
                "select project from members where user=? order by created,project", (user,)
            )
        ]
        members = [
            dict(r)
            for r in db.execute(
                "select user,role from members where project=? order by created,user", (project,)
            )
        ]
    return {"projects": spaces, "members": members}


def ensure_admin(db, actor):
    if not db.execute(
        "select 1 from members where project=? and user=? and role='owner'",
        (actor["project"], actor["user"]),
    ).fetchone():
        raise PermissionError("仅项目创建者可变更成员")


def membership(store, actor, member, remove):
    member = label(member)
    if member == actor["user"]:
        raise ValueError("无法变更自己的成员身份")
    p = actor["project"]
    with store.db(True) as db:
        ensure_admin(db, actor)
        if remove:
            db.execute("DELETE FROM members WHERE user=? AND project=? AND role='member'", (member, p))
            db.execute("DELETE FROM clients WHERE user=? AND project=?", (member, p))
        else:
            if not db.execute("SELECT 1 FROM members WHERE user=?", (member,)).fetchone():
                raise ValueError("请先由本机管理员为该成员建立个人空间")
            db.execute("INSERT OR IGNORE INTO members VALUES(?,?,?,?)", (p, member, "member", stamp()))
    return info(store, actor)


def switch(store, actor, target, create, *, web=False):
    target = label(target)
    user = actor["user"]
    if create:
        with store.db(True) as db:
            if db.execute("SELECT 1 FROM members WHERE project=?", (target,)).fetchone():
                raise ValueError("该项目名称已被使用")
            db.execute("INSERT INTO members VALUES(?,?,?,?)", (target, user, "owner", stamp()))
    if web:
        import time

        ttl = actor["expires"] - time.time()
        if ttl <= 0:
            raise PermissionError("登录已过期")
    else:
        ttl = 12 * 3600
    token = store.issue(
        user, target, actor["client"] if web else "Studio", "studio", True, False, ttl, register=False
    )
    with store.db(True) as db:
        db.execute("DELETE FROM clients WHERE id=?", (actor["id"],))
    return {"token": token}
