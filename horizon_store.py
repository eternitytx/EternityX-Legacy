"""Cross-batch planning storage. The caller owns authorization and scheduling."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS horizon_jobs(
    job TEXT PRIMARY KEY NOT NULL,
    project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    signature TEXT NOT NULL,
    refs TEXT NOT NULL CHECK(json_type(refs)='array'),
    goal TEXT NOT NULL CHECK(goal IN ('theme','project','conflict','evolution')),
    parent TEXT NOT NULL DEFAULT '',
    depth INTEGER NOT NULL DEFAULT 0 CHECK(depth>=0),
    state TEXT NOT NULL CHECK(state IN ('queued','running','done','watch','failed','stale')),
    decision TEXT NOT NULL DEFAULT '{}' CHECK(json_type(decision)='object'),
    watermark INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL, updated INTEGER NOT NULL, due INTEGER NOT NULL,
    UNIQUE(project,owner,generation,signature)
);
CREATE INDEX IF NOT EXISTS horizon_due ON horizon_jobs(state,due);
CREATE TABLE IF NOT EXISTS horizon_scans(
    project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
    signature TEXT NOT NULL, eligible INTEGER NOT NULL, batches INTEGER NOT NULL,
    clusters INTEGER NOT NULL, updated INTEGER NOT NULL,
    PRIMARY KEY(project,owner)
);
"""


def stats(db, who, generation):
    """Count current work separately from usage already incurred, even on stale jobs."""
    # An undispatched job has no ledger entry. An unmetered call makes the
    # aggregate unknown, as does a generation with no calls at all.
    waiting, watching, done, failed, tokens = db.execute("""
        SELECT count(*) FILTER (WHERE h.state IN ('queued','running')),
               count(*) FILTER (WHERE h.state='watch'),
               count(*) FILTER (WHERE h.state='done'),
               count(*) FILTER (WHERE h.state='failed'),
               CASE WHEN count(l.job)=count(l.total_tokens) THEN sum(l.total_tokens) END
        FROM horizon_jobs h LEFT JOIN agent_ledger l
          ON l.project=h.project AND l.owner=h.owner AND l.job=h.job AND l.provider='astra'
        WHERE h.project=? AND h.owner=? AND h.generation=?
    """, (*who, generation)).fetchone()
    return dict(waiting=waiting, watching=watching, done=done, failed=failed, tokens=tokens)
