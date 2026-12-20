"""Personal Studio control plane for Recall's existing two worker threads."""

import hmac
import json
import sqlite3
import time
from typing import Annotated, Literal

from fastapi import Body, Depends, HTTPException
from pydantic import Field

import astra_daily
import sota_review
import model_roles
import model_gateway
import automation_existing as existing
import automation_policy as policy
import filing
import auto_catalog
import catalog_view
import curator
import keeper_state
import learn_api
import learn_store as records
import lookup_policy
import lookup_review
import retrieval_policy
import managed_archive
import managed_learning
import memory_events
from file_guard import local_scan
from memory import digest, stamp

Provider = Literal["flash", "astra"]
Mode = Literal["paused", "local", "managed"]
LABELS = {"legacy": "沿用旧设置", "paused": "暂停", "local": "仅本地", "managed": "智能托管"}


class Overview(records.Strict):
    op: Literal["overview"]


class AstraFullPage(records.Strict):
    op: Literal["astra_full", "astra_reasons"]


class CuratorPage(records.Strict):
    op: Literal["curator"]
    group: str = Field(default="", max_length=80)
    query: str = Field(default="", max_length=80)
    branch: str | None = Field(default=None, max_length=160)
    path: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default_factory=list, max_length=8)
    state: Literal["", "linked", "candidate", "theme"] = ""
    offset: int = Field(default=0, ge=0, le=10_000_000)
    limit: int = Field(default=20, ge=1, le=50)


class CatalogPage(records.Strict):
    op: Literal["catalog"]
    bucket: Literal["", "excluded", "astra", "project", "preference", "decision", "experience",
                    "entity", "event", "fact", "review"] = ""
    offset: int = Field(default=0, ge=0, le=10_000_000)
    limit: int = Field(default=30, ge=1, le=50)


class CatalogChange(records.Strict):
    op: Literal["catalog_exclude", "catalog_restore"]
    generation: int = Field(ge=1, le=2**63 - 1)
    note: records.ID
    revision: int = Field(ge=1, le=2**63 - 1)


class Scope(records.Strict):
    mode: Mode
    providers: list[Provider] = Field(default_factory=list, max_length=2)
    sources: list[records.ID] | None = Field(default=None, max_length=256)
    existing: bool = False
    preserve_existing: bool = False


class Preview(Scope):
    op: Literal["preview"]


class Apply(Scope):
    op: Literal["apply"]
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    consent: bool


class Suggestions(records.Strict):
    op: Literal["suggestions"]
    first_page: bool = False
    bucket: Literal["all", "manual", "automatic", "accepted"] = "all"
    offset: int = Field(default=0, ge=0, le=10_000_000)
    limit: int = Field(default=20, ge=1, le=50)


class Review(records.Strict):
    op: Literal["accept", "reject", "undo", "dismiss_link"]
    job: records.ID
    generation: int = Field(ge=1, le=2**63 - 1)


class SemanticReview(records.Strict):
    op: Literal["review_relation"]
    action: Literal["accept", "reject", "undo"]
    key: str = Field(pattern=r"^[a-f0-9]{64}$")
    guard: str = Field(pattern=r"^[a-f0-9]{64}$")
    generation: int = Field(ge=1, le=2**63 - 1)


class Replay(records.Strict):
    op: Literal["replay"]
    event: records.ID
    generation: int = Field(ge=1, le=2**63 - 1)


class Setting(records.Strict):
    generation: int = Field(ge=0, le=2**63 - 1)
    settings_version: str = Field(pattern=r"^[0-9a-f]{64}$")
    consent: bool


class Cadence(Setting):
    op: Literal["cadence"]
    review_days: int = Field(ge=1, le=90)
    conflict_days: int = Field(ge=1, le=90)


class ModelRole(Setting):
    op: Literal["model_role"]
    role: Literal["flash","astra"]
    slot: str = Field(min_length=1,max_length=128)


class StrongReview(Setting):
    op: Literal["sota_review"]
    slot: str = Field(min_length=1,max_length=128)
    automatic: bool
    drafts: bool | None = None
    delegated: bool | None = None


class Daily(Setting):
    op: Literal["astra_daily"]
    enabled: bool
    hour: int = Field(ge=0, le=23)


class Suspend(Setting):
    op: Literal["suspend", "daily_pause"]
    paused: bool


class Archive(Setting):
    op: Literal["archive"]
    enabled: bool


class DeepLookup(Setting):
    op: Literal["deep_lookup"]
    enabled: bool


class Optimization(Setting):
    op: Literal["optimization"]
    enabled: bool


class Rollback(Setting):
    op: Literal["optimization_rollback"]
    id: records.ID


class FileRule(Setting):
    op: Literal["file_rule"]
    topic: str = Field(min_length=1, max_length=120)
    target: str = Field(min_length=1, max_length=64)


class UnfileRule(Setting):
    op: Literal["unfile_rule"]
    id: records.ID


def settings(db, queue, who):
    cadence = managed_learning.cadence(db, who)
    daily = astra_daily.settings(db, who, queue)
    sota = sota_review.settings(db, who, queue)
    roles = model_roles.settings(db,queue,who)
    archive = managed_archive.overview(db, who)
    if queue.archive is None or not queue.archive.permits(who):
        archive["available"] = False
    elif archive["available"] and archive["enabled"] and not archive["pending"] and not archive["error"]:
        coverage = queue.archive.coverage(db, who)
        if coverage is not None and coverage["total"] == (
            archive["count"] + coverage["scope"] + coverage["content"] + coverage["conflict"]
        ):
            archive["coverage"] = coverage
    options = filing.options(db, who, queue.store.encoder)
    # Bind the user's confirmation to scope and mutable settings. Worker
    # counters and individual archive refreshes must not invalidate it.
    last = db.execute("""SELECT max(rowid) FROM keeper_events
        WHERE project=? AND owner=? AND kind='整理设置'""", who).fetchone()[0]
    hold = policy.hold.state(db, who)
    lookup, lookup_version = lookup_policy.scope(db, queue, who)
    optimization, version_key = retrieval_policy.overview(db, queue, who, lookup["active"])
    version = digest(json.dumps([
        hold["version"] if hold else None, lookup_version, version_key,
        who, policy.generation(db, who), last, cadence, daily, sota, roles, keeper_state.binding(model_roles.catalog(queue,who)), archive["available"], archive["enabled"],
        options, [r[0] for r in db.execute(
            "SELECT id FROM filing_rules WHERE owner=? AND target=? ORDER BY id", (who[1], who[0]))],
    ], sort_keys=True))
    return dict(gateway=model_gateway.summary(queue,who),roles=roles, sota=sota, cadence=cadence, archive=archive, filing=options, settings_version=version,
                deep_lookup=lookup, optimization=optimization)


def change(db, queue, actor, who, cmd):
    current = settings(db, queue, who)
    if not cmd.consent or not hmac.compare_digest(current["settings_version"], cmd.settings_version):
        raise records.Stale("设置或授权已变化，请刷新后再次确认。")
    if isinstance(cmd, Suspend):
        daily = cmd.op == "daily_pause"
        if daily:
            scheduled = astra_daily.settings(db, who, queue)
            if not scheduled["enabled"] or (not cmd.paused and not scheduled["available"]):
                raise records.Stale("需先核对当前 Astra 授权和整理时间。")
        elif policy.saved_mode(db, who) == "paused":
            raise records.Stale("旧设置已停用，请重新选择模式。")
        if policy.hold.set_paused(db, who, daily=daily, paused=cmd.paused):
            label = "Astra 每日整理" if daily else "后台整理"
            keeper_state.record(db, who, "整理设置", label + ("已暂停" if cmd.paused else "已按当前权限恢复"))
            queue._daily_check = queue._semantic_check = queue._astra_check = 0
        return dict(status="ok", mode=policy.mode(db, who), paused=cmd.paused)
    stopping = (isinstance(cmd, (UnfileRule, Rollback)) or
                isinstance(cmd, (Archive, Daily, DeepLookup, Optimization)) and not cmd.enabled)
    if not stopping and policy.mode(db, who) not in ("local", "managed"):
        raise records.Stale("请先启用仅本地或智能托管。")
    if isinstance(cmd, Optimization):
        retrieval_policy.configure(db, queue, who, cmd.enabled)
        detail = "授权 Astra 每日优化检索" if cmd.enabled else "关闭自动优化并恢复原有检索"
    elif isinstance(cmd, Rollback):
        retrieval_policy.rollback(db, queue, who, cmd.id, "manual")
        detail = "撤销检索策略 " + cmd.id[:8]
    elif isinstance(cmd, DeepLookup):
        lookup_policy.configure(db, queue, who, cmd.enabled)
        detail = "允许当前配对的连接自动深查" if cmd.enabled else "关闭自动深查"
    elif isinstance(cmd, Cadence):
        managed_learning.set_cadence(
            db, who, review_days=cmd.review_days, conflict_days=cmd.conflict_days
        )
        detail = f"普通复核 {cmd.review_days} 天，冲突复核 {cmd.conflict_days} 天"
    elif isinstance(cmd, ModelRole):
        try:
            model = model_roles.choose(db,who,queue,cmd.role,cmd.slot)
        except ValueError as exc:
            raise records.Stale(str(exc)) from None
        detail = ("Flash" if cmd.role=="flash" else "SOTA") + " 模型 · " + model
    elif isinstance(cmd, StrongReview):
        if ((model_roles._row(db,who,"astra") or not (cmd.slot=="astra" or cmd.slot.startswith("sota-gpt-")))
                and cmd.slot!=current["sota"]["slot"]):
            raise records.Stale("请在模型设置中单独选择 SOTA 模型。")
        try:
            name = sota_review.select(db, who, queue, cmd.slot, cmd.automatic)
            if cmd.drafts is not None:
                sota_review.draft_review.configure(db,who,queue,cmd.drafts)
            if cmd.delegated is not None:
                sota_review.astra_decisions.configure(db,who,queue,cmd.delegated)
                queue._decision_poll = 0
        except ValueError as exc:
            raise records.Stale(str(exc)) from None
        detail = "SOTA 审核 · " + name + (" · 自动关联" if cmd.automatic else " · 人工复核")
    elif isinstance(cmd, Daily):
        if cmd.enabled and not astra_daily.settings(db, who, queue)["available"]:
            raise records.Stale("请先在智能托管中授权 Astra。")
        astra_daily.configure(db, who, queue, enabled=cmd.enabled, hour=cmd.hour)
        queue._daily_check = 0
        queue._semantic_check = 0
        detail = (f"Astra 每日整理 · 北京时间 {cmd.hour:02d}:00" if cmd.enabled else "关闭 Astra 每日整理")
    elif isinstance(cmd, Archive):
        if queue.archive is None:
            raise records.Stale("本机档案目录不可用。")
        queue.archive.configure(db, actor, cmd.enabled)
        detail = "开启私人 Markdown 档案" if cmd.enabled else "停止并清理私人 Markdown 档案"
    elif isinstance(cmd, FileRule):
        filing.authorize(db, who, cmd.topic, cmd.target, current["filing"])
        detail = "授权新增私人归库引用"
    elif isinstance(cmd, UnfileRule):
        filing.revoke(db, who, cmd.id)
        detail = "撤销归库规则及其私人引用"
    else:
        raise ValueError("未知整理设置。")
    keeper_state.record(db, who, "整理设置", detail)
    return dict(status="ok")


def observe(store, actor, request, *, query=None, items=()):
    """Optional signed host counters. Never fail a normal request or persist the header."""
    values = request.headers.getlist("x-recall-activity")
    if len(values) != 1 or len(values[0]) > 320:
        return
    try:
        from adapters.recall.delivery import decode_activity

        with store.db() as db:
            db.execute("PRAGMA busy_timeout=8")
            who = records.authorize(db, actor)
            uid = actor["id"]
            if policy.mode(db, who) == "paused" or not policy.paired(db, who, uid):
                return
            verifier = db.execute(
                "SELECT verifier FROM learn_installations WHERE client=?", (uid,)
            ).fetchone()
            counts = decode_activity(values[0], verifier[0])
            if not counts:
                return
            minute = counts.pop("minute")
            data = json.dumps(counts, sort_keys=True)
            # A re-pair, revocation or pause between the read and the write wins.
            db.execute("BEGIN IMMEDIATE")
            if not policy.paired(db, who, uid) or policy.mode(db, who) == "paused":
                return
            if not db.execute(
                "SELECT 1 FROM learn_installations WHERE client=? AND verifier=?", (uid, verifier[0])
            ).fetchone():
                return
            if query:
                records.offer_context(db, who, uid, query, items)
            db.execute(
                """INSERT INTO automation_activity VALUES(?,?,?,?)
                ON CONFLICT(client) DO UPDATE SET minute=excluded.minute,counts=excluded.counts,
                received=excluded.received WHERE excluded.minute>=automation_activity.minute
                AND (excluded.counts<>automation_activity.counts OR excluded.minute>automation_activity.minute)""",
                (uid, minute, data, int(time.time())),
            )
    except (sqlite3.Error, ImportError, ValueError, TypeError, PermissionError, KeyError, OSError):
        return


def connections(db, who):
    row = policy.record(db, who)
    approved = json.loads(row["sources"]) if row else {}
    result = []
    for grant in learn_api._grants(db, who):
        uid = grant["id"]
        key = policy.paired(db, who, uid)
        eligible = policy.allows(db, who, "learn", client=uid)
        activity = db.execute(
            "SELECT received,counts FROM automation_activity WHERE client=?", (uid,)
        ).fetchone()
        grant.update(
            paired=bool(key),
            effective=eligible,
            authorized=bool(key and approved.get(uid) == key),
            activity=dict(received=activity[0], **json.loads(activity[1])) if key and activity else None,
        )
        if grant.get("host", {}).get("origin") in ("declared", "operator"):
            grant["consult"] = bool(db.execute("""SELECT 1 FROM keeper_grants g
                JOIN keeper_settings k ON k.project=g.project AND k.owner=g.owner
                WHERE g.project=? AND g.owner=? AND g.client=? AND k.cloud=1""", (*who, uid)).fetchone())
        result.append(grant)
    return result


def exceptions(db, who):
    # The total counts and existing routes are visible to the owner. No material
    # is returned in the preview or passed to a model to estimate its scope.
    def count(table, extra=""):
        return db.execute(
            "SELECT count(*) FROM " + table + " WHERE project=? AND owner=? " + extra, who
        ).fetchone()[0]

    pref = records.settings(db, who)
    patrol = db.execute("SELECT enabled FROM keeper_settings WHERE project=? AND owner=?", who).fetchone()
    return dict(
        capture=bool(pref["enabled"]),
        capture_model=pref["model"],
        policy=pref["policy"],
        threshold=pref["threshold"],
        patrol=bool(patrol and patrol[0]),
        discovery=bool(count("discovery_spaces")),
        private=count("agent_private"),
        plans=count("agent_plans"),
        processing=count("learn_events", "AND status IN ('queued','running','failed')"),
        briefs=[
            dict(r)
            for r in db.execute(
                """SELECT topic,provider,state FROM project_briefs
                    WHERE project=? AND owner=? AND state<>'off' AND provider IN ('flash','astra')
                    ORDER BY topic""",
                who,
            )
        ],
    )


def _scope(db, who, queue, cmd):
    if len(set(cmd.providers)) != len(cmd.providers) or (
        cmd.sources is not None and len(set(cmd.sources)) != len(cmd.sources)
    ):
        raise ValueError("授权范围包含重复项。")
    if cmd.mode != "managed" and (cmd.providers or cmd.sources or cmd.existing or cmd.preserve_existing):
        raise ValueError("仅智能托管可授权后台模型。")
    if cmd.existing and cmd.preserve_existing:
        raise ValueError("请选择保留当前授权或授权全部合格版本。")
    routes = policy.bindings(queue, who, cmd.providers)
    if set(routes) != set(cmd.providers):
        raise PermissionError("当前身份未配置所选模型。")
    grants = connections(db, who)
    clients = {g["id"]: policy.paired(db, who, g["id"]) for g in grants if g["paired"]}
    ids = sorted(clients if cmd.sources is None else cmd.sources) if routes else []
    if (not routes and (cmd.sources or cmd.existing or cmd.preserve_existing)) or not set(ids) <= clients.keys():
        raise PermissionError("所选来源未配对、已失效或不在当前授权范围内。")
    return routes, {uid: clients[uid] for uid in ids}, grants


def _retained(db, who, cmd, inventory):
    if cmd.existing:
        return inventory
    if not cmd.preserve_existing:
        return {}
    saved = existing.approved(db, who, policy.generation(db, who))
    return {uid:key for uid,key in inventory.items() if saved.get(uid) == key}


def preview(db, who, queue, cmd):
    routes, sources, grants = _scope(db, who, queue, cmd)
    inventory = existing.verified(db, who)
    retained = _retained(db, who, cmd, inventory)
    suspended = policy.hold.suspended(db, who)
    if suspended:
        # During a hold, a previously opened editor must never be able to
        # grant a new source, provider, binding, or revision, even via HTTP.
        old = policy.record(db, who)
        if not (cmd.mode == "managed" and old and old["mode"] == "managed"
                and routes.items() <= json.loads(old["providers"]).items()
                and sources.items() <= json.loads(old["sources"]).items()
                and retained.items() <= existing.approved(db, who, old["generation"]).items()):
            raise records.Stale("暂停期间仅能撤销授权，不能新增授权或切换模式。")
    selected = [
        dict(
            id=c["id"],
            client=c["client"],
            device=c["device"],
            channel=c["channel"],
            computer=c["computer"],
            program=c["program"],
            agent=c["agent"],
            capture=bool(not suspended and cmd.mode != "paused" and c["paired"]),
            cloud=c["id"] in sources,
        )
        for c in grants
        if c["enabled"] or c["paired"]
    ]
    current = policy.mode(db, who)
    detail = exceptions(db, who)
    # Include authorizations and material revision range, not changing counters,
    # in the server-calculated confirmation. Never return hashes of credentials.
    state = db.execute(
        """SELECT count(*),count(*) FILTER(WHERE scope='private' AND status='active')
                           FROM notes WHERE project=? AND owner=?""",
        who,
    ).fetchone()
    last = db.execute("SELECT max(seq) FROM memory_events WHERE project=? AND owner=?", who).fetchone()[0]
    generation = policy.generation(db, who)
    hold = policy.hold.state(db, who)
    daily = astra_daily._setting(db, who)
    binding = [
        who,
        current,
        generation,
        cmd.mode,
        routes,
        sources,
        cmd.existing,
        cmd.preserve_existing,
        retained,
        selected,
        list(state),
        last,
        {k: v for k, v in detail.items() if k not in ("processing", "briefs")},
        [(b["topic"], b["provider"]) for b in detail["briefs"]],
        hold["version"] if hold else None,
        (daily["version"], astra_daily.settings(db, who, queue)) if daily else None,
        settings(db, queue, who)["settings_version"],
    ]
    blocked = [
        "身份或配对失效",
        "仅本地、受限或敏感内容",
        "无可靠来源的历史记录和管理端录入",
        "其他用户、共享记录及资料库",
    ]
    return dict(
        mode=cmd.mode,
        current=current,
        generation=generation,
        total=state[0],
        active=state[1],
        connections=selected,
        existing=dict(eligible=len(inventory), selected=len(retained)),
        providers=[dict(key=k, model=queue.providers_for(who)[k].model) for k in routes],
        exceptions=detail,
        excluded=blocked,
        fingerprint=digest(json.dumps(binding, sort_keys=True)),
        note=("后台保持暂停。撤回的托管授权不会在恢复时自动开启。独立项目摘要和主动咨询须分别管理。"
              + ("撤销 Astra 将同时关闭每日整理并撤销全库许可。" if "astra" not in routes else
                 "普通存量授权与每日全库许可各自独立。")) if suspended else
        "切换后旧计划与单条 Flash 提炼停用，未结采集、待核对或已采纳的整理建议会失效。已发送的调用继续结算，晚到结果不会生效。"
        + ("既有单项目授权仍按原范围执行。" if cmd.mode == "managed" else "不会在后台外发。")
        + ("旧版停用将撤销涉及本空间的私人归库规则，停止并清理本空间受管 Markdown 档案，恢复时需重新授权。临时暂停请使用新版设置。"
           if cmd.mode == "paused" else "")
        + "手动检索、保存与单独授权的主动咨询不变。",
    )


def switch(db, who, queue, cmd):
    reviewed = preview(db, who, queue, cmd)
    if not cmd.consent or not hmac.compare_digest(cmd.fingerprint, reviewed["fingerprint"]):
        raise records.Stale("策略、记忆或授权已变化，请重新预演并核对。")
    previous = policy.mode(db, who)
    saved = policy.record(db, who)
    previous_generation = policy.generation(db, who)
    inventory = _retained(db, who, cmd, existing.verified(db, who)) if cmd.existing or cmd.preserve_existing else {}
    routes, sources, _ = _scope(db, who, queue, cmd)
    schedule = astra_daily._setting(db, who)
    if schedule and routes.get("astra") != schedule["binding"]:
        # An explicit departure from this Astra binding is a revocation. A
        # later change back to managed must not reactivate the old schedule.
        astra_daily.configure(db, who, queue, enabled=False, hour=0)
        schedule = None
    if policy.hold.suspended(db, who):
        # preview has just verified a strict subset under the very same
        # writer lock. Keep unrelated jobs, source identities and receipts.
        at = stamp()
        db.execute("""UPDATE automation_modes SET providers=?,sources=?,updated=?
                    WHERE project=? AND owner=?""",
                   (json.dumps(routes),json.dumps(sources),at,*who))
        existing.bind(db, who, previous_generation, inventory)
        keeper_state.record(db, who, "整理设置", "暂停期间收窄托管授权")
        return dict(mode="paused",generation=previous_generation,updated=at,suspended=True)
    if (previous == cmd.mode and saved and json.loads(saved["providers"]) == routes
            and json.loads(saved["sources"]) == sources
            and existing.approved(db, who, previous_generation) == inventory):
        return dict(mode=cmd.mode, generation=previous_generation, updated=saved["updated"], unchanged=True)
    generation = previous_generation + 1
    keep_full = (schedule and previous == "managed" and cmd.mode == "managed"
                 and astra_daily.settings(db, who, queue)["full_read"])
    at = stamp()
    # Invalidate old work under the same write lock as the new policy. Never
    # cancel an independent, explicitly requested consultation or erase its bill.
    records.cancel(db, who)
    db.execute(
        """DELETE FROM learn_context_refs WHERE client IN
               (SELECT client FROM learn_clients WHERE project=? AND owner=?) AND event=''""",
        who,
    )
    records.bump(db, who)
    if previous == "paused" or cmd.mode == "paused":
        records.renew(db, who, int(time.time()))
    memory_events.cancel(db, who)
    managed_learning.cancel(db, who)
    db.execute(
        """DELETE FROM agent_inbox WHERE plan IN
                  (SELECT id FROM agent_plans WHERE project=? AND owner=?)""",
        who,
    )
    db.execute(
        """UPDATE agent_jobs SET state='cancelled', updated=? WHERE project=? AND owner=?
                  AND (id IN (SELECT job FROM agent_origins) OR mode='watch')
                  AND state IN ('queued','checking','thinking','verifying')""",
        (at, *who),
    )
    db.execute(
        """UPDATE project_briefs SET state='interrupted',job='',updated=?
                  WHERE project=? AND owner=? AND state='running'""",
        (at, *who),
    )
    routes, sources, _ = _scope(db, who, queue, cmd)
    db.execute(
        "INSERT OR REPLACE INTO automation_modes VALUES(?,?,?,?,?,?,?)",
        (*who, cmd.mode, generation, json.dumps(routes), json.dumps(sources), at),
    )
    if keep_full:
        # A change to ordinary sources or Flash is not a new full-read grant.
        # Preserve only a live, independently verified receipt for this binding.
        db.execute("""UPDATE astra_daily_access SET generation=?
            WHERE project=? AND owner=? AND generation=? AND binding=?""",
            (generation, *who, previous_generation, schedule["binding"]))
    existing.bind(db, who, generation, inventory)
    db.execute(
        "INSERT INTO automation_history VALUES(?,?,?,?,?,?,?,?)",
        (*who, generation, previous, cmd.mode, json.dumps(sorted(routes)), len(sources), at),
    )
    if cmd.mode != "paused":
        db.execute("INSERT OR IGNORE INTO keeper_settings VALUES(?,?,1,0,'',0)", who)
        db.execute("UPDATE keeper_settings SET due=0 WHERE project=? AND owner=? AND enabled=1", who)
    keeper_state.record(
        db, who, "全局整理", f"{LABELS[previous]} → {LABELS[cmd.mode]}，第 {generation} 版"
    )
    return dict(mode=cmd.mode, generation=generation, updated=at)


def dashboard(db, queue, who):
    from keeper import report

    row = policy.record(db, who)
    enabled = json.loads(row["providers"]) if row else {}
    available = queue.providers_for(who)
    active = policy.bindings(queue, who, available)
    providers = [
        dict(
            key=k,
            configured=k in available,
            model=available[k].model if k in available else "",
            authorized=k in enabled and active.get(k) == enabled[k],
        )
        for k in ("flash", "astra")
    ]
    history = [
        dict(r, providers=json.loads(r["providers"]))
        for r in db.execute(
            """SELECT generation,previous,mode,providers,source_count,changed FROM automation_history
           WHERE project=? AND owner=? ORDER BY generation DESC LIMIT 20""",
            who,
        )
    ]
    learning = learn_api.overview(db, queue, who, learn_api.Overview(op="overview", limit=8))
    learning["pending"], learning["conflicts"] = db.execute(
        """
        SELECT count(*), coalesce(sum(conflict<>0),0) FROM learn_events
        WHERE project=? AND owner=? AND status='pending'""",
        who,
    ).fetchone()
    replayable = [
        dict(r)
        for r in db.execute(
            """
        SELECT w.event,w.reason,e.received FROM memory_work w
        JOIN memory_events e ON e.id=w.event AND e.project=w.project AND e.owner=w.owner
        JOIN memory_cursors c ON c.project=w.project AND c.owner=w.owner AND c.generation=w.generation
        JOIN automation_modes a ON a.project=w.project AND a.owner=w.owner AND a.generation=w.generation
        JOIN notes n ON n.id=e.note AND n.revision=e.revision AND n.status='active' AND n.scope='private'
                       AND n.project=w.project AND n.owner=w.owner
        WHERE w.project=? AND w.owner=? AND w.state='failed' AND c.suspended=0
          AND a.mode IN ('local','managed') ORDER BY e.seq DESC LIMIT 20""",
            who,
        )
    ]
    totals = dict(
        db.execute(
            """SELECT count(*) calls,coalesce(sum(total_tokens),0) known_tokens,
        coalesce(sum(total_tokens IS NULL),0) unknown,coalesce(sum(status='running'),0) running
        FROM agent_ledger WHERE project=? AND owner=?""",
            who,
        ).fetchone()
    )
    totals["total_tokens"] = None if totals["unknown"] else totals["known_tokens"]
    totals["rows"] = report(db, who)["rows"][:30]
    project_changes = [
        dict(r)
        for r in db.execute(
            """SELECT topic,provider,state,updated
                     FROM project_briefs WHERE project=? AND owner=? AND state<>'off'
                       AND provider IN ('flash','astra') ORDER BY updated DESC LIMIT 8""",
            who,
        )
    ]
    managed = managed_learning.overview(db, who)
    controls = settings(db, queue, who)
    controls["deep_lookup"]["review"] = lookup_review.latest(db, who)
    controls["filing"]["recent"] = filing.recent(db, who)
    return dict(
        project=who[0],
        owner=who[1],
        mode=policy.mode(db, who),
        suspended=policy.hold.suspended(db, who),
        resume_mode=policy.saved_mode(db, who),
        generation=policy.generation(db, who),
        history=history,
        worker=queue.status(db, who),
        connections=connections(db, who),
        existing=existing.report(db, who, policy.generation(db, who)),
        exceptions=exceptions(db, who),
        providers=providers,
        learning={
            k: learning[k]
            for k in ("today", "items", "queue", "sources", "version", "pending", "conflicts", "feedback")
        },
        replayable=replayable,
        events=memory_events.stats(db, who),
        managed=managed,
        daily=astra_daily.overview(db, who, queue),
        catalog=auto_catalog.overview(db, who, queue),
        curator=curator.overview(db, who, queue),
        recovery_hints=managed_learning.recovery_hints(db, who),
        usage=totals,
        projects=project_changes,
        **controls,
    )


def manage(queue, actor, cmd):
    if (not actor["private"] or actor["access"] != "studio"
            or actor["client"] == "Studio Picture Review"):
        raise PermissionError("仅本人私人空间的管理凭证可以调整整理方式。")
    who = records.identity(actor)
    writing = isinstance(cmd, (Apply, Review, SemanticReview, Replay, Setting, CatalogChange))
    with queue.store.db(writing) as db, local_scan():
        if not writing:
            db.execute("BEGIN")
        import agent_queue

        if not agent_queue.authorized(db, who, actor["id"]):
            raise PermissionError("管理会话已过期或离开当前空间。")
        if isinstance(cmd, Overview):
            return dashboard(db, queue, who)
        if isinstance(cmd, Preview):
            return preview(db, who, queue, cmd)
        if isinstance(cmd, AstraFullPage):
            import astra_full
            if cmd.op == "astra_reasons":
                return astra_full.reasons(db, who, queue)
            return astra_full.report(db, who, queue)
        if isinstance(cmd, CuratorPage):
            return curator.page(db, who, cmd, queue)
        if isinstance(cmd, CatalogPage):
            return catalog_view.page(db, who, bucket=cmd.bucket, offset=cmd.offset, limit=cmd.limit, queue=queue)
        if isinstance(cmd, Suggestions):
            import evolution

            with policy.hold.inspect_receipts(db, who):
                page = managed_learning.suggestions(db, who, queue, offset=cmd.offset, limit=cmd.limit,
                                                    bucket=cmd.bucket, first_page=cmd.first_page)
                effects = evolution.reviewed(db, actor, queue, jobs=[
                    item["job"] for item in page["items"] if item["state"] == "accepted"
                ])
            for item in page["items"]:
                item.setdefault("effect", effects.get(item["job"]))
            return page
        if isinstance(cmd, Apply):
            response = switch(db, who, queue, cmd)
        else:
            if cmd.generation != policy.generation(db, who):
                raise records.Stale("策略已变化，请刷新后再操作。")
            if isinstance(cmd, Setting):
                response = change(db, queue, actor, who, cmd)
            elif isinstance(cmd, SemanticReview):
                import semantic_store
                response = semantic_store.review(db, who, queue, cmd)
            elif isinstance(cmd, CatalogChange):
                auto_catalog.change(db, who, cmd, queue)
                response = dashboard(db, queue, who)
            elif isinstance(cmd, Replay):
                if policy.mode(db, who) not in ("local", "managed") or not memory_events.replay(
                    db, who, cmd.event, cmd.generation
                ):
                    raise records.Stale("该任务不可重放或来源已变化。")
                response = dict(status="queued")
            else:
                response = managed_learning.review(db, who, queue, cmd.job, cmd.op)
    # Run cleanup only after a successful commit, outside the writer lock.
    if (isinstance(cmd, Archive) and not cmd.enabled
            or isinstance(cmd, Apply) and cmd.mode == "paused"):
        queue.maintain_archive(force=False)
    for event in queue.wake.values():
        event.set()
    return response


def mount(app, queue, admin):
    model_gateway.mount(app,queue,admin)
    @app.post("/v1/studio/automation")
    def automation(
        p: Annotated[
            Overview | Preview | Apply | Suggestions | Review | SemanticReview | Replay
            | Cadence | Daily | ModelRole | StrongReview | Suspend | Archive | DeepLookup | Optimization | Rollback | FileRule | UnfileRule
            | CatalogPage | CatalogChange | CuratorPage | AstraFullPage, Body(discriminator="op")
        ],
        c=Depends(admin),
    ):
        try:
            return manage(queue, c, p)
        except records.Stale as exc:
            raise HTTPException(409, str(exc)) from None
