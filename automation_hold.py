"""Temporary stops never replace a consent, a pairing or a policy generation.

An existing grant is necessary but never sufficient for dispatch. The durable
gate is checked in the claiming transaction. Work that was already sent is
fenced off in the pause transaction, even across an immediate resume.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS automation_holds(
    project TEXT NOT NULL, owner TEXT NOT NULL,
    suspended INTEGER NOT NULL DEFAULT 0, daily_paused INTEGER NOT NULL DEFAULT 0,
    version TEXT NOT NULL, capture_epoch TEXT NOT NULL DEFAULT '', resumed REAL NOT NULL DEFAULT 0,
    PRIMARY KEY(project, owner)
);
CREATE TRIGGER IF NOT EXISTS automation_holds_forget AFTER DELETE ON members BEGIN
    DELETE FROM automation_holds WHERE project=OLD.project AND owner=OLD.user;
END;
"""

# Use in the queued-job selectors, before ORDER BY / LIMIT, so a paused owner
# cannot starve another one. Both columns in the subquery are non-null.
READY = """ AND (project,owner) NOT IN
    (SELECT project,owner FROM automation_holds WHERE suspended=1) """
MANAGED_READY = READY + """ AND (trigger<>'daily' OR (project,owner) NOT IN
    (SELECT project,owner FROM automation_holds WHERE daily_paused=1)) """


def state(db, who):
    return db.execute("SELECT * FROM automation_holds WHERE project=? AND owner=?", who).fetchone()


def suspended(db, who):
    row = state(db, who)
    return bool(row and row["suspended"])


def daily_paused(db, who):
    row = state(db, who)
    return bool(row and row["daily_paused"])


def capture_marker(db, who, client):
    from memory import digest

    # Offline deliveries cannot be retroactively attributed to a resumed
    # session. A new receipt must not alter the original source binding.
    marker = db.execute("SELECT epoch,since FROM learn_epochs WHERE client=?", (client,)).fetchone()
    row = state(db, who)
    if not row or not row["capture_epoch"]:
        return marker
    epoch = digest("|".join([client, row["capture_epoch"], marker["epoch"] if marker else ""]))[:32]
    return dict(epoch=epoch, since=max(row["resumed"], marker["since"] if marker else 0))


def _fence(db, who, *, daily):
    """Leave queues and completed decisions intact. Only retire in-flight work."""
    from memory import stamp

    now = stamp()
    scope = " AND trigger='daily'" if daily else ""
    db.execute("""UPDATE managed_tasks SET state='stale',reason='authorization',updated=?
        WHERE project=? AND owner=? AND state='running'""" + scope, (now, *who))
    db.execute("""UPDATE astra_semantic_jobs SET state='stale',reason='authorization',updated=?
        WHERE project=? AND owner=? AND state='running'""", (int(time.time()), *who))
    if daily:
        return
    # Snapshot work without network requests can be claimed again. A previous
    # worker can no longer commit against its obsolete 'running' attempt.
    db.execute("""UPDATE memory_work SET state='retry',reason='retry',due=0
        WHERE project=? AND owner=? AND state='running'""", who)
    # A local candidate is safe to calculate again. A dispatched model must
    # only be billed; the original evidence can still be reviewed by its owner.
    db.execute("""UPDATE learn_events SET status='queued',attempts=max(0,attempts-1),updated=?
        WHERE project=? AND owner=? AND status='running' AND
        (model='rules' OR NOT EXISTS (SELECT 1 FROM agent_ledger WHERE job=learn_events.id))""", (now,*who))
    db.execute("""UPDATE learn_events SET status='pending',reason='仅保留本地候选，等待本人审核',
        failure='后台暂停，未采纳在途结果',updated=? WHERE project=? AND owner=? AND status='running'""",
        (now,*who))
    db.execute("DELETE FROM learn_context_refs WHERE event='' AND client IN "
               "(SELECT client FROM learn_clients WHERE project=? AND owner=?)",who)
    for table in ("brain_runs", "horizon_jobs", "astra_full_jobs"):
        db.execute(f"""UPDATE {table} SET state='stale',reason='authorization'
            WHERE project=? AND owner=? AND state='running'""", who)
    db.execute("""UPDATE agent_jobs SET state='cancelled',updated=?
        WHERE project=? AND owner=? AND state IN ('checking','thinking','verifying')
        AND (mode='watch' OR id IN (SELECT job FROM agent_origins))""", (now,*who))
    db.execute("""UPDATE project_briefs SET state='interrupted',job='',updated=?
        WHERE project=? AND owner=? AND state='running'""", (now,*who))


def set_paused(db, who, *, daily, paused):
    import learn_store
    from memory import new_id

    if not db.in_transaction or type(paused) is not bool:
        raise ValueError("请在当前空间确认暂停范围")
    if (daily_paused if daily else suspended)(db, who) == paused:
        return False
    field = "daily_paused" if daily else "suspended"
    db.execute(f"""INSERT INTO automation_holds(project,owner,{field},version) VALUES(?,?,?,?)
        ON CONFLICT(project,owner) DO UPDATE SET {field}=excluded.{field},version=excluded.version""",
        (*who, int(paused), new_id()))
    if not daily:
        # Invalidate previously opened client and capture editors as well.
        # The pairing fingerprint does not depend on this concurrency counter.
        learn_store.bump(db, who)
    if paused:
        _fence(db, who, daily=daily)
    elif not daily:
        db.execute("UPDATE automation_holds SET capture_epoch=?,resumed=? WHERE project=? AND owner=?",
                   (new_id(), time.time(), *who))
    return True


# Validate *existing* evidence against the stored, currently valid grants.
# Scope is local to one call, one read snapshot and one owner. It can never
# bypass an actual revocation, private flag, policy change or dispatch gate.
_review = ContextVar("existing_recall_evidence", default=None)


@contextmanager
def inspect_receipts(db, who):
    token = _review.set((db, tuple(who)))
    try:
        yield
    finally:
        _review.reset(token)


def inspecting(db, who):
    return _review.get() == (db, tuple(who))
