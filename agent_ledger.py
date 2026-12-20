"""Daily cloud call budgets. The caller owns transactions and job authorization.

Use Store.db(True) for writes. Reservations belong to their Shanghai start day,
even if a response or startup recovery occurs after midnight.
"""

from datetime import datetime
import re
from zoneinfo import ZoneInfo

from adapters.recall.client import blocked

SHANGHAI = ZoneInfo("Asia/Shanghai")
PROVIDERS = ("flash", "astra")
FINAL = ("ok", "invalid", "error", "interrupted")
COUNTERS = ("input_tokens", "output_tokens", "total_tokens")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_ledger(
    seq INTEGER PRIMARY KEY,
    project TEXT NOT NULL, owner TEXT NOT NULL, job TEXT NOT NULL,
    provider TEXT NOT NULL CHECK(provider IN ('flash','astra')),
    model TEXT NOT NULL, day TEXT NOT NULL,
    max_tokens INTEGER NOT NULL CHECK(max_tokens > 0),
    status TEXT NOT NULL DEFAULT 'running'
        CHECK(status IN ('running','ok','invalid','error','interrupted')),
    input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER,
    elapsed_ms INTEGER NOT NULL DEFAULT 0 CHECK(elapsed_ms >= 0),
    UNIQUE(project,owner,job,provider),
    CHECK((input_tokens IS NULL AND output_tokens IS NULL AND total_tokens IS NULL)
       OR (status <> 'running' AND input_tokens IS NOT NULL AND output_tokens IS NOT NULL
           AND total_tokens IS NOT NULL AND input_tokens >= 0 AND output_tokens >= 0
           AND input_tokens + output_tokens = total_tokens AND total_tokens <= max_tokens))
);
CREATE INDEX IF NOT EXISTS agent_ledger_day ON agent_ledger(project,owner,day,provider);
"""


class BudgetExceeded(Exception):
    """Do not dispatch a call if admission failed, including a duplicate job step."""


def _day(now):
    if now is None:
        now = datetime.now(SHANGHAI)
    if now.utcoffset() is None:
        raise ValueError("预算时间必须带时区")
    return now.astimezone(SHANGHAI).date().isoformat()


def _count(value):
    return type(value) is int and 0 <= value < 2**63


def _limits(limits, provider):
    if provider not in PROVIDERS:
        raise ValueError("未知供应商")
    calls, tokens = limits[provider]["calls"], limits[provider]["tokens"]
    if not _count(calls) or not _count(tokens):
        raise ValueError("预算上限无效")
    return calls, tokens


def reserve(db, identity, job_id, provider, model, max_tokens, limits, *, now=None):
    """Admit at most one call per job/provider across all days, in one write statement."""
    calls, tokens = _limits(limits, provider)
    if not _count(max_tokens) or not max_tokens:
        raise ValueError("预扣数量无效")
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id) or blocked(job_id):
        raise ValueError("任务标识无效")
    if (
        not isinstance(model, str)
        or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,127}", model)
        or "://" in model
        or blocked(model)
    ):
        raise ValueError("模型标识无效")
    day = _day(now)
    inserted = db.execute(
        """INSERT INTO agent_ledger(project,owner,job,provider,model,day,max_tokens)
           SELECT ?,?,?,?,?,?,?
           WHERE ? OR (SELECT COUNT(*) < ? AND COALESCE(SUM(COALESCE(total_tokens,max_tokens)),0) <= ?
                  FROM agent_ledger WHERE project=? AND owner=? AND day=? AND provider=?)
           ON CONFLICT(project,owner,job,provider) DO NOTHING""",
        (*identity, job_id, provider, model, day, max_tokens,
         limits.get('unlimited') is True, calls, tokens - max_tokens, *identity, day, provider),
    )
    if inserted.rowcount != 1:
        raise BudgetExceeded("日预算不足或该步骤已经预扣")


def _usage(usage):
    if isinstance(usage, dict):
        counts = tuple(usage.get(k) for k in COUNTERS)
        if all(map(_count, counts)) and counts[0] + counts[1] == counts[2]:
            return counts
    return None, None, None


def finish(db, identity, job_id, provider, status, usage, elapsed_ms):
    """First terminal transition wins. Unusable accounting never releases a reservation."""
    if provider not in PROVIDERS or status not in FINAL or not _count(elapsed_ms):
        raise ValueError("结算参数无效")
    counts = _usage(usage)
    db.execute(
        """UPDATE agent_ledger SET status=?,elapsed_ms=?,
               (input_tokens,output_tokens,total_tokens)=(SELECT ?,?,? WHERE ? <= max_tokens)
           WHERE project=? AND owner=? AND job=? AND provider=? AND status='running'""",
        (status, elapsed_ms, *counts, counts[2], *identity, job_id, provider),
    )


def recover(db):
    """Run at startup before dispatch, retaining every outstanding token hold."""
    db.execute("UPDATE agent_ledger SET status='interrupted' WHERE status='running'")


def stats(db, identity, limits, *, now=None):
    result = {}
    for provider in PROVIDERS:
        calls, tokens = _limits(limits, provider)
        result[provider] = dict(calls=0, tokens=0, reserved=0, call_limit=calls, token_limit=tokens)
    for provider, calls, tokens, reserved in db.execute(
        """SELECT provider, COUNT(*), COALESCE(SUM(total_tokens),0),
                  SUM(CASE WHEN total_tokens IS NULL THEN max_tokens ELSE 0 END)
           FROM agent_ledger WHERE project=? AND owner=? AND day=? GROUP BY provider""",
        (*identity, _day(now)),
    ):
        result[provider].update(calls=calls, tokens=tokens, reserved=reserved)
    return result


def steps(db, identity, job_id):
    return [
        dict(provider=provider, model=model, status=status, elapsed_ms=elapsed,
             usage={} if total is None else dict(zip(COUNTERS, (inputs, outputs, total))))
        for provider, model, status, inputs, outputs, total, elapsed in db.execute(
            """SELECT provider,model,status,input_tokens,output_tokens,total_tokens,elapsed_ms
               FROM agent_ledger WHERE project=? AND owner=? AND job=? ORDER BY seq""",
            (*identity, job_id),
        )
    ]
