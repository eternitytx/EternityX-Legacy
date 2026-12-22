"""Per-owner, per-project operating limits, cost estimates and local-only exceptions."""

from datetime import datetime, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import Field

import agent_ledger as ledger
import agent_models as models
import agent_tools as tools
from memory import digest, stamp

SHANGHAI = ZoneInfo("Asia/Shanghai")

SCHEMA = """
CREATE TABLE IF NOT EXISTS managed_model_choices(
 project TEXT NOT NULL, owner TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('flash','astra')),
 slot TEXT NOT NULL, binding TEXT NOT NULL, PRIMARY KEY(project,owner,role));
CREATE TRIGGER IF NOT EXISTS managed_model_end AFTER DELETE ON members BEGIN
 DELETE FROM managed_model_choices WHERE project=OLD.project AND owner=OLD.user;
END;

CREATE TABLE IF NOT EXISTS agent_settings(
    project TEXT NOT NULL, owner TEXT NOT NULL, settings TEXT NOT NULL, updated TEXT NOT NULL,
    PRIMARY KEY(project,owner)
);
CREATE TABLE IF NOT EXISTS agent_private(
    project TEXT NOT NULL, owner TEXT NOT NULL, note TEXT NOT NULL, PRIMARY KEY(project,owner,note)
);
CREATE TABLE IF NOT EXISTS agent_dispatch(
    job TEXT NOT NULL, provider TEXT NOT NULL, returned_model TEXT, diagnostic TEXT,
    started TEXT NOT NULL, PRIMARY KEY(job,provider)
);
CREATE TRIGGER IF NOT EXISTS agent_policy_revoke AFTER DELETE ON members
BEGIN
    DELETE FROM agent_settings WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM agent_private WHERE project=OLD.project AND owner=OLD.user;
END;
CREATE TRIGGER IF NOT EXISTS agent_dispatch_removed AFTER DELETE ON agent_jobs
BEGIN
    DELETE FROM agent_dispatch WHERE job=OLD.id;
END;
"""


class Limit(tools.Strict):
    calls: int = Field(ge=0, le=500)
    tokens: int = Field(ge=0, le=5_000_000)
    input_rate: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)
    output_rate: float | None = Field(default=None, ge=0, le=10000, allow_inf_nan=False)


class Limits(tools.Strict):
    # Old clients and saved policies without a switch keep their explicit budgets.
    unlimited: bool = False
    flash: Limit = Field(default_factory=lambda: Limit(calls=60, tokens=240000))
    astra: Limit = Field(
        default_factory=lambda: Limit(calls=8, tokens=64000, input_rate=8, output_rate=40)
    )
    task_tokens: int = Field(default=24000, ge=0, le=50000)
    rounds: int = Field(default=2, ge=1, le=4)


class Overview(tools.Strict):
    op: Literal["overview"]


class Update(tools.Strict):
    op: Literal["settings"]
    previous: str = Field(pattern=r"^[a-f0-9]{64}$")
    limits: Limits


class Private(tools.Strict):
    op: Literal["private"]
    note: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    revision: int = Field(ge=1, le=2**63 - 1)
    enabled: bool


def read(db, identity):
    row = db.execute(
        "SELECT settings FROM agent_settings WHERE project=? AND owner=?", identity
    ).fetchone()
    return Limits.model_validate_json(row[0]) if row else Limits(unlimited=True)


def update(db, identity, cmd):
    current = read(db, identity)
    if cmd.previous != digest(current.model_dump_json()):
        raise ValueError("预算已在另一端更改，请刷新后重试。")
    for limit in (cmd.limits.flash, cmd.limits.astra):
        if (limit.input_rate is None) != (limit.output_rate is None):
            raise ValueError("输入和输出单价请同时填写或同时留空。")
    db.execute(
        "INSERT OR REPLACE INTO agent_settings VALUES(?,?,?,?)",
        (*identity, cmd.limits.model_dump_json(), stamp()),
    )


def protect(db, identity, cmd):
    tools.load(db, identity, [(cmd.note, cmd.revision)])
    if cmd.enabled:
        db.execute("INSERT OR IGNORE INTO agent_private VALUES(?,?,?)", (*identity, cmd.note))
        db.execute("DELETE FROM agent_inbox WHERE note=?", (cmd.note,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='managed_refs'").fetchone():
            db.execute("""UPDATE managed_tasks SET state='stale',reason='local_only',findings='[]',updated=?
                WHERE project=? AND owner=? AND job IN (SELECT job FROM managed_refs WHERE note=?)
                  AND state IN ('queued','running','pending','accepted')""", (stamp(), *identity, cmd.note))
        db.execute(
            """UPDATE agent_jobs SET state='cancelled',updated=? WHERE project=? AND owner=?
               AND mode IN ('flash','astra','progressive') AND state IN ('queued','checking','thinking','verifying')
               AND EXISTS(SELECT 1 FROM json_each(refs) WHERE json_extract(value,'$[0]')=?)""",
            (stamp(), *identity, cmd.note),
        )
    else:
        db.execute(
            "DELETE FROM agent_private WHERE project=? AND owner=? AND note=?",
            (*identity, cmd.note),
        )


def ensure_allowed(db, identity, notes):
    for n in notes:
        if db.execute(
            "SELECT 1 FROM agent_private WHERE project=? AND owner=? AND note=?",
            (*identity, n["id"]),
        ).fetchone():
            raise PermissionError("已标记为仅本地的记忆不能发送给云端。")


def admit(db, identity, job, provider, model, message, *, destination=None):
    limits = read(db, identity)
    size = models.allowance(provider, model, message, destination) if destination else models.allowance(provider,model,message)
    previous = ledger.steps(db, identity, job)
    spent = sum(r["usage"].get("total_tokens", limits.task_tokens) for r in previous)
    if len(previous) >= limits.rounds or (
        not limits.unlimited and size + spent > limits.task_tokens
    ):
        raise ledger.BudgetExceeded
    ledger.reserve(db, identity, job, provider, model, size, limits.model_dump())
    db.execute(
        "INSERT INTO agent_dispatch(job,provider,started) VALUES(?,?,?)", (job, provider, stamp())
    )


def finish(db, identity, job, provider, status, usage, elapsed, actual, diagnostic):
    ledger.finish(db, identity, job, provider, status, models.counters(usage), elapsed)
    db.execute(
        "UPDATE agent_dispatch SET returned_model=?, diagnostic=? WHERE job=? AND provider=?",
        (actual, diagnostic, job, provider),
    )


def steps(db, identity, job):
    items = ledger.steps(db, identity, job)
    extra = {
        row["provider"]: row
        for row in db.execute("SELECT * FROM agent_dispatch WHERE job=?", (job,))
    }
    for item in items:
        row = extra.get(item["provider"])
        if row:
            item.update(
                returned_model=row["returned_model"],
                diagnostic=row["diagnostic"],
                started=row["started"],
            )
    return items


def summary(db, identity):
    limits = read(db, identity)
    return ledger.stats(db, identity, limits.model_dump())


def overview(db, identity, providers):
    limits = read(db, identity)
    today = datetime.now(SHANGHAI).date()
    days = [(today - timedelta(days=i)).isoformat() for i in reversed(range(7))]
    usage = {
        key: dict(
            calls=0, ok=0, errors=0, missing=0, inputs=0, outputs=0, by_day={day: 0 for day in days}
        )
        for key in models.PROVIDERS
    }
    for row in db.execute(
        """SELECT day,provider,COUNT(*) calls,SUM(status='ok') ok,
               SUM(status IN ('error','invalid','interrupted')) errors,
               SUM(total_tokens IS NULL) missing,COALESCE(SUM(input_tokens),0) inputs,
               COALESCE(SUM(output_tokens),0) outputs FROM agent_ledger
           WHERE project=? AND owner=? AND day BETWEEN ? AND ? GROUP BY day,provider""",
        (*identity, days[0], days[-1]),
    ):
        item = usage[row["provider"]]
        item["by_day"][row["day"]] = row["inputs"] + row["outputs"]
        for k in ("calls", "ok", "errors", "missing", "inputs", "outputs"):
            item[k] += row[k]
    for key, item in usage.items():
        rate = getattr(limits, key)
        item["estimated_usd"] = (
            None
            if item["missing"] or rate.input_rate is None or rate.output_rate is None
            else round(
                (item["inputs"] * rate.input_rate + item["outputs"] * rate.output_rate) / 1_000_000,
                6,
            )
        )
    protected = [
        r[0]
        for r in db.execute("SELECT note FROM agent_private WHERE project=? AND owner=?", identity)
    ]
    return dict(
        limits=limits.model_dump(),
        previous=digest(limits.model_dump_json()),
        usage=usage,
        budgets=summary(db, identity),
        providers=models.describe(providers),
        local_only=protected,
        day=days[-1],
    )
