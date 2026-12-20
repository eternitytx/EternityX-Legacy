"""Studio review and explicit grants for the automatic learning service."""

from collections import Counter
from datetime import datetime, time as midnight
import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import Body, Depends, HTTPException, Request
from pydantic import Field

from file_guard import local_scan
import keeper_state
import learn_cycle as cycle
import learn_store as records
from memory import stamp

LANES = {
    "queued": ("queued", "running"), "pending": ("pending",),
    "history": (*cycle.WRITTEN, "undone"), "ignored": ("ignored", "rejected"), "failed": ("failed",),
}


class Overview(records.Strict):
    op: Literal["overview"]
    lane: Literal["all", "pending", "history", "failed", "ignored", "queued"] = "all"
    offset: int = Field(default=0, ge=0, le=10000000)
    limit: int = Field(default=20, ge=1, le=50)


class Write(records.Strict):
    version: int = Field(ge=0, le=2**63-1)


class Settings(Write):
    op: Literal["settings"]
    enabled: bool
    policy: Literal["balanced", "review", "explicit"]
    threshold: float = Field(ge=.90, le=1., allow_inf_nan=False)
    model: Literal["rules", "flash"]


class Client(Write):
    op: Literal["client"]
    client: records.ID
    enabled: bool
    channel: records.Channel
    device: str = Field(min_length=1, max_length=60)


class SourceNames(Write):
    op: Literal["source_names"]
    client: records.ID
    computer: str = Field(max_length=80)
    program: str = Field(max_length=60)
    agent: str = Field(max_length=60)


def name_source(db, who, cmd):
    # This must never call bind(): editing display metadata cannot reopen consent,
    # rotate an installation epoch or cancel work already in flight.
    if not records.writer(db, who, cmd.client) or not db.execute(
        "SELECT 1 FROM learn_clients WHERE project=? AND owner=? AND client=?", (*who, cmd.client)
    ).fetchone():
        raise PermissionError("只能标注本人已绑定的客户端。")
    values = [v.strip() for v in (cmd.computer, cmd.program, cmd.agent)]
    for value in values:
        if value and (not value.isprintable() or not records.safe(value)):
            raise ValueError("来源名称不能包含敏感信息或控制字符。")
    db.execute("INSERT OR REPLACE INTO learn_source_names VALUES(?,?,?,?)", (cmd.client, *values))
    records.bump(db, who)


class Review(Write):
    op: Literal["approve", "reject", "retry", "undo", "restore"]
    ids: list[records.ID] = Field(min_length=1, max_length=30)


class RestoreVersion(Write):
    op: Literal["restore_version"]
    ids: list[records.ID] = Field(min_length=1, max_length=1)
    current_revision: int = Field(ge=1, le=2**63-1)


def _grants(db, who):
    import device_policy
    import device_registry

    tools_only = set()
    if device_policy.installed(db):
        tools_only = {row[0] for row in db.execute(
            "SELECT d.client FROM device_clients d JOIN clients c ON d.client=c.id "
            "WHERE d.channel='mcp' AND c.project=? AND c.user=?", who)}
    return device_registry.with_hosts(db, who, [
        dict(id=row["id"], client=row["client"], enabled=bool(row["enabled"]),
             computer=row["computer"] or "", program=row["program"] or "", agent=row["agent"] or "",
             channel=row["channel"] or "api", device=row["device"] or "",
             events=row["events"], updated=row["updated"] or "", eligible=True)
        for row in db.execute("""SELECT c.id,c.client,g.channel,g.device,g.enabled,g.updated,n.computer,n.program,n.agent,
                    (SELECT count(*) FROM learn_events e WHERE e.client=c.id
                     AND e.project=c.project AND e.owner=c.user
                     AND NOT EXISTS (SELECT 1 FROM learn_history h WHERE h.note=e.note
                         AND h.revision=e.applied_revision AND h.action='restore_version')) events
            FROM clients c LEFT JOIN learn_clients g ON g.client=c.id AND g.owner=c.user
                 AND g.project=c.project LEFT JOIN learn_source_names n ON n.client=g.client
                 WHERE c.project=? AND c.user=? AND c.access='write'
                 AND c.private=1 AND (c.expires=0 OR c.expires>?) ORDER BY c.created DESC,c.id""",
            (*who, time.time()))
        if row["id"] not in tools_only
    ])


def _item(db, who, row):
    out = {k: row[k] for k in (
        "id", "status", "action", "channel", "device", "origin", "kind", "title", "body", "evidence",
        "confidence", "reason", "created", "updated", "note", "revision", "previous_revision", "model",
        "failure", "attempts",
    )}
    names = db.execute("SELECT computer,program,agent FROM learn_event_names WHERE event_id=?",
                       (row["id"],)).fetchone()
    if names:
        out.update(dict(names))
    out.update(client=row["label"], client_id=row["client"], occurred_at=records.utc(row["occurred"]),
               conflict=bool(row["conflict"]), can_approve=False, can_undo=False, can_restore=False,
               can_retry=False, previous="", current="", current_status="", current_revision=0,
               applied_revision=row["applied_revision"], can_restore_version=False)
    current = cycle.source(db, who, row["note"], archived=True)
    if (row["note"] and not current) or (row["evidence"] and not records.safe(row["evidence"])):
        out.update(title="当前资料不可用", body="", evidence="", note="", reason="来源状态或保护范围发生变化")
        return out
    if row["previous_revision"]:
        previous = cycle.version(db, who, row["note"], row["previous_revision"])
        if previous:
            out["previous"] = previous["body"]
    if current and cycle.restorable(db, who, row, current):
        out.update(can_restore_version=True, current=current["body"], current_status=current["status"],
                   current_revision=current["revision"])
    if row["status"] == "pending":
        out["can_approve"] = (cycle.can_create(db, who, row) if row["action"] == "add"
                              else cycle.can_change(db, who, row, current))
    elif current and current["revision"] == row["revision"]:
        out["can_undo"] = bool(cycle.reversal(db, who, row, current, False))
        out["can_restore"] = bool(cycle.reversal(db, who, row, current, True))
    elif row["status"] == "failed":
        out["can_retry"] = bool(records.active(db, who, row["client"]) and records.settings(db, who)["enabled"])
    return out


def overview(db, queue, who, cmd):
    import retrieval_feedback

    pref = records.settings(db, who)
    provider = queue.providers_for(who).get("flash")
    where = " WHERE project=? AND owner=?"
    extra, params = "", who
    if cmd.lane != "all":
        states = LANES[cmd.lane]
        extra = " AND status IN (" + ",".join("?" for _ in states) + ")"
        params += states
    total = db.execute("SELECT COUNT(*) FROM learn_events" + where + extra, params).fetchone()[0]
    items = [_item(db, who, row) for row in db.execute(
        "SELECT * FROM learn_events" + where + extra + " ORDER BY rowid DESC LIMIT ? OFFSET ?",
        (*params, cmd.limit, cmd.offset))]
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    start = int(datetime.combine(now.date(), midnight.min, tzinfo=now.tzinfo).timestamp())
    counts = Counter(dict(db.execute("SELECT status,count(*) FROM learn_events" + where +
                                     " AND received>=? GROUP BY status", (*who, start))))
    counts["ignored"] += counts["rejected"]
    today = {k: counts[k] for k in ("added", "updated", "merged", "ignored", "pending", "retired", "undone")}
    # Report actual writes on the day they happened, even if the user later
    # undid, restored, or approved yesterday's suggestion.
    actions = Counter(dict(db.execute("""SELECT action,count(*) FROM learn_history
        WHERE project=? AND owner=? AND at>=? GROUP BY action""", (*who, records.utc(start)))))
    for action, outcome in cycle.OUTCOMES.items():
        today[outcome] = actions[action]
    today["undone"] = actions["undo"]
    stats = {"queued": 0, "running": 0, "failed": 0, "oldest_seconds": 0}
    for status, count, first in db.execute(
        "SELECT status,count(*),min(received) FROM learn_events" + where +
        " AND status IN ('queued','running','failed') GROUP BY status", who):
        stats[status] = count
        if status != "failed":
            stats["oldest_seconds"] = max(stats["oldest_seconds"], int(time.time())-first)
    usage = dict(db.execute("""SELECT count(*) calls, sum(l.input_tokens) input_tokens,
            sum(l.output_tokens) output_tokens, sum(l.total_tokens) total_tokens,
            count(*)-count(l.total_tokens) unknown FROM agent_ledger l JOIN learn_events e
            ON l.job=e.id AND l.project=e.project AND l.owner=e.owner
            WHERE l.project=? AND l.owner=? AND l.provider='flash'""", who).fetchone())
    if not usage["calls"]:
        usage.update(input_tokens=0, output_tokens=0, total_tokens=0)
    return dict(
        version=pref["version"], enabled=bool(pref["enabled"]), policy=pref["policy"],
        threshold=pref["threshold"], model=pref["model"], usage=usage, today=today,
        queue=stats, clients=_grants(db, who), total=total, offset=cmd.offset,
        feedback=retrieval_feedback.summary(db, who, items),
        sources=[{k: v for k, v in dict(row).items() if v is not None} for row in db.execute("""
            SELECT device,channel,n.computer,n.program,n.agent,COUNT(*) events
            FROM learn_events e LEFT JOIN learn_event_names n ON n.event_id=e.id
            WHERE project=? AND owner=?
            AND NOT EXISTS (SELECT 1 FROM learn_history h WHERE h.note=e.note
                AND h.revision=e.applied_revision AND h.action='restore_version')
            GROUP BY device,channel,n.computer,n.program,n.agent
            ORDER BY events DESC,device,channel""", who)],
        limit=cmd.limit, items=items, providers=[
            dict(key="rules", label="本地规则", available=True),
            dict(key="flash", label="DeepSeek Flash", available=bool(provider)),
        ],
    )


def settings(db, queue, who, cmd):
    provider = queue.providers_for(who).get("flash")
    if cmd.model == "flash" and not provider:
        raise PermissionError("当前身份尚未配置可用的 Flash 模型。")
    binding = keeper_state.binding({"flash": provider}) if cmd.model == "flash" else ""
    previous = records.settings(db, who)
    since = int(time.time())
    if cmd.enabled and previous["since"] and not previous["enabled"]:
        import device_policy

        inherited = device_policy.before_resume(db, who)
        records.renew(db, who, since)
        if inherited:
            device_policy._sources(db, who, inherited)
    records.bump(db, who)
    records.cancel(db, who)
    db.execute("""UPDATE learn_settings SET enabled=?,policy=?,threshold=?,model=?,binding=?,since=?
        WHERE project=? AND owner=?""",
        (int(cmd.enabled), cmd.policy, cmd.threshold, cmd.model, binding, since, *who))
    if not cmd.enabled:
        db.execute("DELETE FROM learn_invites WHERE project=? AND owner=?", who)
    keeper_state.record(db, who, "自动记忆", ("已开启" if cmd.enabled else "已关闭") +
                        (" · 待审线索允许 Flash 辅助" if cmd.model == "flash" else " · 本地规则"))


def review(db, queue, who, cmd):
    if len(set(cmd.ids)) != len(cmd.ids) or (cmd.op == "restore" and len(cmd.ids) != 1):
        raise ValueError("请核对选择的记录。")
    reversed_notes = set()
    for uid in cmd.ids:
        row = db.execute("SELECT * FROM learn_events WHERE project=? AND owner=? AND id=?",
                         (*who, uid)).fetchone()
        if not row:
            cycle.stale()
        item = dict(row)
        if cmd.op == "reject":
            if row["status"] != "pending":
                cycle.stale()
            db.execute("""UPDATE learn_events SET status='rejected',body='',evidence='',prior_hint='',
                title='',subject='',note='',reason='本人未采纳',updated=? WHERE id=?""", (stamp(), uid))
        elif cmd.op == "approve":
            if not _item(db, who, row)["can_approve"]:
                cycle.stale()
            cycle.apply(db, queue.store, item, reviewed=True)
            item.update(reason=cycle.APPROVED + item["reason"])
            cycle.finish(db, item)
        elif cmd.op == "restore_version":
            cycle.restore_version(db, queue.store, item, cmd.current_revision)
        elif cmd.op in ("undo", "restore"):
            # The enclosing write transaction includes every revision and its events.
            # Never walk back multiple revisions of one note by changing ID order.
            if item["note"] in reversed_notes:
                cycle.stale()
            reversed_notes.add(item["note"])
            cycle.reverse(db, queue.store, item, cmd.op == "restore")
        elif cmd.op == "retry":
            if not _item(db, who, row)["can_retry"]:
                cycle.stale()
            db.execute("""UPDATE learn_events SET status='queued',attempts=0,due=0,failure='',updated=?
                WHERE id=?""", (stamp(), uid))
    records.bump(db, who)
    action = dict(approve="采纳", reject="拒绝", undo="撤销", restore="恢复",
                  restore_version="恢复历史版本", retry="重试")[cmd.op]
    keeper_state.record(db, who, "自动记忆", f"本人{action} {len(cmd.ids)} 项")


def manage(queue, actor, cmd):
    if not actor["private"] or actor["access"] != "studio":
        raise PermissionError("请使用本人私人空间的管理凭证。")
    who = records.identity(actor)
    writing = cmd.op != "overview"
    with queue.store.db(writing) as db, local_scan():
        if not writing:
            db.execute("BEGIN")
        if not db.execute("SELECT 1 FROM members WHERE project=? AND user=?", who).fetchone():
            raise PermissionError("当前身份已退出该空间。")
        if not writing:
            return overview(db, queue, who, cmd)
        previous = records.settings(db, who)
        if cmd.version != previous["version"]:
            raise records.Stale("自动记忆已发生变化，请刷新核对。")
        if isinstance(cmd, (Settings, Client)):
            import automation_hold

            if automation_hold.suspended(db, who):
                if cmd.enabled:
                    raise records.Stale("后台暂停期间不能开启自动采集或来源。")
                if isinstance(cmd, Settings) and (
                    cmd.policy != previous["policy"] or cmd.threshold != previous["threshold"]
                    or cmd.model not in (previous["model"], "rules")
                ):
                    raise records.Stale("后台暂停期间只能关闭采集，不可改变入库或外发策略。")
        if isinstance(cmd, Settings):
            settings(db, queue, who, cmd)
        elif isinstance(cmd, SourceNames):
            name_source(db, who, cmd)
        elif isinstance(cmd, Client):
            records.bind(db, who, cmd.client, cmd.enabled, cmd.channel, cmd.device)
        else:
            review(db, queue, who, cmd)
    if cmd.op == "retry":
        queue.wake[False].set()
    return dict(ok=True, changed=len(cmd.ids) if isinstance(cmd, Review) else 1)


def mount(app, queue, actor, admin):
    def installation(request: Request):
        values = request.headers.getlist("x-recall-learning-proof")
        if len(values) > 1:
            raise HTTPException(400, "安装凭据重复")
        return values[0] if values else None

    @app.get("/v1/learning/status")
    def learning_status(request: Request, c=Depends(actor), proof=Depends(installation)):
        import automation_api

        result = records.status(queue.store, c, proof)
        if result["enabled"] and result["verified"] and result["bound"]:
            automation_api.observe(queue.store, c, request)
        return result

    @app.post("/v1/learning")
    def learn(p: records.Delivery, c=Depends(actor), proof=Depends(installation)):
        try:
            return records.enqueue(queue, c, p, proof)
        except records.Full as exc:
            raise HTTPException(429, str(exc)) from None

    @app.post("/v1/learning/activate")
    def activate_learning(p: records.Enrollment, c=Depends(actor)):
        return records.enroll(queue.store, c, p)

    @app.post("/v1/learning/device")
    def learning_device(p: records.DeviceConsent, c=Depends(actor), proof=Depends(installation)):
        return records.device_consent(queue.store, c, p, proof)

    @app.post("/v1/studio/learning")
    def configure_learning(
        p: Annotated[Overview | Settings | Client | SourceNames | Review | RestoreVersion, Body(discriminator="op")],
        c=Depends(admin),
    ):
        try:
            return manage(queue, c, p)
        except records.Stale as exc:
            raise HTTPException(409, str(exc)) from None
