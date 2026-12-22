"""Versioned SQLite snapshots, verified against row counts and hashes, always restored in a new root."""

from contextlib import closing
import base64
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from pathlib import Path

from memory import Store, stamp

TABLES = ("notes", "revisions", "members", "calls", "prefs")


# Every supported Agent table is optional for pre-Agent and partially upgraded stores.
EMPTY_AGENT = ("agent_watch", "agent_inbox", "agent_origins", "agent_plans")
AGENT_TABLES = EMPTY_AGENT + (
    "agent_jobs", "agent_changes", "agent_settings", "agent_private",
    "agent_dispatch", "agent_ledger", "agent_links",
)
LEGACY_AGENT = {"agent_jobs", "agent_changes", "agent_watch"}
TERMINAL = ("ready", "cancelled", "failed", "stale")

# New automation tables are optional on stores predating 2.0. A newly introduced
# scheduler must declare how to remove its authority before we export the store.
# Installed by optional services, never required to reopen a bare Store.
OPTIONAL_AUTOMATION = (
    "astra_project_steps", "astra_project_scans", "astra_project_runs",
    "retrieval_consents", "retrieval_experiments", "retrieval_groups", "retrieval_changes",
    "instant_link_pages", "instant_link_access",
    "astra_review_log", "astra_dispositions", "astra_delegation", "draft_results", "draft_checks", "draft_access", "sota_review_choice", "managed_model_choices", "astra_daily_books", "astra_daily_access",
    "astra_semantic_jobs", "astra_semantic_reviews",
    "astra_daily_runs", "astra_daily_schedule",
    "astra_owner_followups", "astra_owner_requests", "astra_full_jobs", "history_channels",
    "horizon_jobs", "horizon_scans", "brain_runs", "curator_plans", "curator_runs", "curator_dirty",
    "catalog_entries", "catalog_exclusions",
    "managed_archive", "managed_pages", "managed_cadence", "managed_support",
    "filing_links", "filing_rules", "memory_learning_fence",
)
EMPTY_AUTOMATION = (
    "managed_refs", "managed_tasks", "managed_cursor", "managed_capture",
    "automation_activity", "automation_existing", "automation_history", "automation_modes", "automation_holds",
    "learn_context_refs", "automation_turns", "automation_lookup_grants",
    "automation_lookup_reviews", "automation_lookup_checked",
    "memory_work", "memory_cursors", "memory_revoked",
)
# Device revocation can delete derived clients and fire pairing/queue triggers.
# Strip registrations child-first, before clearing the resulting transient state.
_DEVICE_TABLES = ("device_labels", "device_locations", "device_clients", "device_keys")
_STRIP_ORDER = _DEVICE_TABLES + EMPTY_AUTOMATION + OPTIONAL_AUTOMATION
AUTOMATION_TABLES = _STRIP_ORDER + ("memory_events",)


def _automation(db, *, clear=False):
    names = set()
    for name, kind in db.execute(
        """SELECT lower(name),type FROM sqlite_master WHERE type IN ('table','view') AND
           (lower(name) GLOB 'device_*' OR lower(name) GLOB 'managed_*' OR lower(name) GLOB 'automation_*'
            OR lower(name) GLOB 'memory_*' OR lower(name) GLOB 'filing_*' OR lower(name) GLOB 'catalog_*'
            OR lower(name) GLOB 'curator_*' OR lower(name) GLOB 'brain_*' OR lower(name) GLOB 'horizon_*'
            OR lower(name) GLOB 'astra_*' OR (lower(name) GLOB 'retrieval_*' AND lower(name)<>'retrieval_traces')
            OR lower(name) GLOB 'draft_*' OR lower(name) GLOB 'sota_review_*'
            OR lower(name) GLOB 'instant_link_*'
            OR lower(name) IN ('history_channels','learn_context_refs'))"""
    ):
        if kind != "table" or name not in AUTOMATION_TABLES:
            raise ValueError("不支持的自动整理快照结构")
        names.add(name)
    for name in _STRIP_ORDER:
        if name not in names:
            continue
        if clear:
            db.execute("DELETE FROM " + name)
        elif db.execute("SELECT 1 FROM " + name + " LIMIT 1").fetchone():
            if name in _DEVICE_TABLES:
                raise ValueError("快照包含设备授权或客户端登记")
            raise ValueError("快照包含自动整理授权、临时引用或待处理任务")
    if "memory_events" in names:
        # Keep revision identity and receipt linkage. A portable event cannot
        # become a trusted origin even if a matching client label is registered.
        if clear:
            db.execute("UPDATE memory_events SET client='' WHERE client<>''")
        elif db.execute(
            """SELECT 1 FROM memory_events e LEFT JOIN revisions r
               ON r.note=e.note AND r.revision=e.revision
               WHERE e.client IS NOT '' OR r.note IS NULL OR e.previous_revision IS NOT e.revision-1
                 OR json_extract(r.record,'$.project') IS NOT e.project
                 OR json_extract(r.record,'$.owner') IS NOT e.owner
                 OR json_extract(r.record,'$.scope') IS NOT e.scope
                 OR json_extract(r.record,'$.status') IS NOT e.status LIMIT 1"""
        ).fetchone():
            raise ValueError("快照包含原客户端绑定或失配的记忆修订")
    return names


def _attachments(db, tables):
    """Check real payloads against their source, even with a freshly hashed manifest."""
    if "sources" in tables:
        if db.execute(
            """SELECT 1 FROM sources s LEFT JOIN source_blobs b ON b.id=s.id
               WHERE s.lane='asset' AND b.id IS NULL LIMIT 1"""
        ).fetchone():
            raise ValueError("快照缺少资料附件")
        for digest, raw in db.execute(
            "SELECT s.source_hash,b.data FROM source_blobs b LEFT JOIN sources s ON s.id=b.id"
        ):
            if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("资料附件校验失败")
    if "pictures" in tables:
        for digest, raw in db.execute("SELECT digest,original FROM pictures WHERE source IS NULL"):
            if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("图片原件校验失败")
        if db.execute(
            """SELECT 1 FROM pictures p WHERE p.source IS NOT NULL AND NOT EXISTS (
                 SELECT 1 FROM sources s JOIN source_blobs b ON b.id=s.id
                 WHERE s.id=p.source AND s.project=p.project AND s.owner=p.owner
                   AND s.source_hash=p.digest AND s.scope='private' AND s.lane='asset') LIMIT 1"""
        ).fetchone():
            raise ValueError("图片引用与资料附件不匹配")


def _agent_tables(db):
    present = set()
    for name, kind in db.execute(
        "SELECT lower(name),type FROM sqlite_master WHERE lower(name) GLOB 'agent_*' "
        "AND type IN ('table','view')"
    ):
        if kind != "table" or name not in AGENT_TABLES:
            raise ValueError("不支持的 Agent 快照结构")
        present.add(name)
    return present


def _derived(db, *, clear=False):
    """Keep inert history and protections, never carry permission to act."""
    tables = {r[0].lower() for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "pictures" in tables:
        if clear:
            db.execute("""UPDATE pictures SET enabled=0,job=NULL,
                       diagnostic=CASE WHEN job IS NULL THEN diagnostic ELSE '识别中断，请重新确认。' END
                       WHERE enabled=1 OR job IS NOT NULL""")
        elif db.execute(
            "SELECT 1 FROM pictures WHERE enabled OR job IS NOT NULL LIMIT 1"
        ).fetchone():
            raise ValueError("快照包含图片授权或未完成的识别")
    for table in ("studio_accounts", "project_briefs", "discovery_spaces", "discovery_index", "keeper_settings", "keeper_grants", "keeper_requests", "session_pins", "learn_settings",
                  "learn_source_names", "learn_clients", "learn_invites", "learn_installations", "learn_epochs", "atlas_state"):
        if table not in tables:
            continue
        if clear:
            db.execute("DELETE FROM " + table)
        elif db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone():
            raise ValueError("快照包含管家授权或待撤销批次")
    if "learn_events" in tables:
        if clear:
            db.execute("""DELETE FROM learn_events WHERE status IN ('queued','running','failed')""")
        elif db.execute("""SELECT 1 FROM learn_events WHERE status IN ('queued','running','failed')
                        LIMIT 1""").fetchone():
            raise ValueError("快照包含尚未完成的自动记忆请求")
    if "adaptation_grants" not in tables:
        return
    # A published row only identifies its existing share. Learning's tick()
    # dispatches pending rows. Keep revoked rows to invalidate old previews.
    unsafe = "state='pending'"
    if "adaptation_shares" in tables:
        unsafe += """ OR (state='published' AND NOT EXISTS (
            SELECT 1 FROM adaptation_shares s WHERE s.permission=adaptation_grants.id
            AND s.project=adaptation_grants.project AND s.owner=adaptation_grants.owner
            AND s.withdrawn IS NULL))"""
    else:
        unsafe += " OR state='published'"
    if clear:
        db.execute("UPDATE adaptation_grants SET state='revoked' WHERE " + unsafe)
    elif db.execute("SELECT 1 FROM adaptation_grants WHERE " + unsafe + " LIMIT 1").fetchone():
        raise ValueError("快照包含待发布授权或无对应副本的发布记录")


def _strip_agent(db):
    tables = _agent_tables(db)
    if "agent_jobs" in tables:
        # Client and plan deletion triggers turn pending jobs into cancelled history.
        # Remove them first, while the original state is still available.
        db.execute("""DELETE FROM agent_jobs
                      WHERE state IN ('queued','checking','thinking','verifying')""")
        db.execute("UPDATE agent_jobs SET session=NULL,binding=NULL,requested=NULL")
    for table in EMPTY_AGENT:
        if table in tables:
            db.execute("DELETE FROM " + table)
    if "agent_ledger" in tables:
        # Preserve the reservation and Shanghai day even when its job was removed.
        from agent_ledger import recover

        recover(db)


def _check_agent(db, tables, *, legacy=False):
    for table in EMPTY_AGENT:
        if table in tables and db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone():
            raise ValueError("快照包含 Agent 计划、监听或收件箱")
    if "agent_jobs" in tables:
        # Older backups nulled session and binding, but kept the idempotency key.
        allow_request = legacy and tables == LEGACY_AGENT
        if db.execute(
            """SELECT 1 FROM agent_jobs WHERE state IS NULL OR state NOT IN (?,?,?,?)
               OR session IS NOT NULL OR binding IS NOT NULL
               OR (requested IS NOT NULL AND ?=0) LIMIT 1""",
            (*TERMINAL, allow_request),
        ).fetchone():
            raise ValueError("快照包含未完成任务或请求授权")
    if "agent_ledger" in tables and db.execute(
        "SELECT 1 FROM agent_ledger WHERE status='running' LIMIT 1"
    ).fetchone():
        raise ValueError("快照包含未结算的模型请求")
    if "agent_settings" in tables:
        from agent_policy import Limits

        for (value,) in db.execute("SELECT settings FROM agent_settings"):
            try:
                Limits.model_validate_json(value)
            except ValueError:
                raise ValueError("快照中的 Agent 预算设置无效") from None


def _check_revisions(db):
    # Older stores need not have an event for every revision. Check the
    # authoritative rows independently, including migration-only records.
    if db.execute(
        """SELECT 1 FROM revisions r LEFT JOIN notes n ON n.id=r.note
           WHERE n.id IS NULL OR r.revision<1 OR r.revision>n.revision
             OR NOT json_valid(r.record)
             OR json_extract(r.record,'$.id') IS NOT r.note
             OR json_extract(r.record,'$.revision') IS NOT r.revision
             OR json_extract(r.record,'$.project') IS NOT n.project
             OR json_extract(r.record,'$.owner') IS NOT n.owner
           LIMIT 1"""
    ).fetchone() or db.execute(
        """SELECT 1 FROM notes n LEFT JOIN revisions r ON r.note=n.id AND r.revision=n.revision
           WHERE r.note IS NULL OR json_extract(r.record,'$.scope') IS NOT n.scope
             OR json_extract(r.record,'$.status') IS NOT n.status
             OR json_extract(r.record,'$.title') IS NOT n.title
             OR json_extract(r.record,'$.body') IS NOT n.body
             OR json_extract(r.record,'$.kind') IS NOT n.kind
           LIMIT 1"""
    ).fetchone():
        raise ValueError("笔记与修订版本、归属或内容不一致")


def inspect(file, *, _legacy=False):
    with file.open("rb") as src:
        checksum = hashlib.file_digest(src, "sha256").hexdigest()
    db = sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("SQLite 完整性校验未通过")
        if db.execute("SELECT count(*) FROM clients").fetchone()[0]:
            raise ValueError("快照包含凭证记录")
        if (
            db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='network_grants'"
            ).fetchone()
            and db.execute("SELECT 1 FROM network_grants LIMIT 1").fetchone()
        ):
            raise ValueError("快照包含网络授权")
        tables = list(TABLES)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='project_records'").fetchone():
            tables.append("project_records")
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_receipts'"
        ).fetchone():
            tables.append("review_receipts")
        if db.execute(
            "select count(*) from sqlite_master where type='table' and name='sources'"
        ).fetchone()[0]:
            tables.extend(("sources", "source_blobs", "source_words"))
        _check_revisions(db)
        _derived(db)
        for table in ("pictures", "picture_calls"):
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                tables.append(table)
        _attachments(db, tables)
        tables.extend(sorted(_automation(db)))
        agent = _agent_tables(db)
        _check_agent(db, agent, legacy=_legacy)
        tables.extend(name for name in AGENT_TABLES if name in agent)
        counts = {table: db.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in tables}
        live = db.execute("SELECT count(*) FROM notes WHERE status='active'").fetchone()[0]
        return {
            "sha256": checksum,
            "counts": counts,
            "active": live,
            "schema": db.execute("PRAGMA user_version").fetchone()[0],
        }
    finally:
        db.close()


def backup(store, path):
    path = Path(path).resolve()
    if path.exists():
        raise FileExistsError("快照路径已存在")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".snapshot-", dir=path.parent) as stage:
        root = Path(stage)
        file = root / "recall.sqlite"
        dst = sqlite3.connect(file)
        try:
            with store.db() as db:
                db.backup(dst)
            _automation(dst, clear=True)
            _strip_agent(dst)
            dst.execute("DELETE FROM clients")
            _derived(dst, clear=True)
            # Stripping grants can itself advance the curator epoch.
            if dst.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='curator_dirty'").fetchone():
                dst.execute("DELETE FROM curator_dirty")
            dst.commit()
            dst.execute("VACUUM")
        finally:
            dst.close()
        file.chmod(0o600)
        info = inspect(file)
        (root / "manifest.json").write_text(json.dumps({"created": stamp(), **info}, indent=2))
        if path.exists():
            raise FileExistsError(str(path))
        root.rename(path)
    return info


def _rebuild(root, encoder, info):
    rebuilt = Store(root, encoder)
    with rebuilt.db() as db:
        _derived(db)
        _automation(db)
        _check_agent(db, _agent_tables(db))
        n = db.execute(
            "SELECT count(*) FROM indexdb.vectors WHERE model=?", (encoder.key,)
        ).fetchone()[0]
        if n != info["active"]:
            raise ValueError("向量重建数量不符")
        if db.execute("SELECT count(*) FROM keywords").fetchone()[0] != n:
            raise ValueError("全文索引数量不符")


def restore(source, target, encoder):
    target = Path(target).resolve()
    if target.exists():
        raise FileExistsError("恢复目标必须是新目录")
    manifest = json.loads((source / "manifest.json").read_text())
    file = source / "recall.sqlite"
    if file.is_symlink() or not file.is_file():
        raise ValueError("快照文件不可用")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=target.parent) as temp:
        root = Path(temp)
        restored = root / "recall.sqlite"
        shutil.copyfile(file, restored)
        restored.chmod(0o600)
        info = inspect(restored, _legacy=True)
        if any(manifest.get(k) != v for k, v in info.items()) or info["schema"] != 2:
            raise ValueError("快照校验值或版本不匹配")
        # Only migrate the verified private copy, never the original snapshot.
        if set(info["counts"]).intersection(AGENT_TABLES) == LEGACY_AGENT:
            with closing(sqlite3.connect(restored)) as db:
                if db.execute("SELECT 1 FROM agent_jobs WHERE requested IS NOT NULL LIMIT 1").fetchone():
                    db.execute("UPDATE agent_jobs SET requested=NULL")
                    db.commit()
                    db.execute("VACUUM")
        _rebuild(root, encoder, info)
        if target.exists():
            raise FileExistsError(str(target))
        root.rename(target)
    return info


# Local, full-store migration. Never execute schema, SQL, paths or commands from
# the transfer file. Triggers in the local schema require revisions before receipts.
_JSON_TABLES = (
    "members", "prefs", "notes", "revisions", "project_records", "review_receipts",
    "memory_events", "calls", "retrieval_traces", "sources", "source_blobs", "pictures",
    "picture_calls", "atlas_entries", "atlas_labels", "evolution_life", "evolution_edges",
    "evolution_events", "adaptation_grants", "adaptation_shares", "adaptation_signals",
    "adaptation_pairs", "adaptation_trials", "adaptation_history", "agent_jobs", "agent_changes",
    "agent_settings", "agent_private", "agent_dispatch", "agent_ledger", "agent_links",
    "keeper_goals", "keeper_events", "learn_events", "learn_event_names", "learn_history",
)
_JSON_VERSION = "recall-portable/1"


def _columns(db, table):
    return {r[1]: r[2] for r in db.execute("PRAGMA table_info(" + table + ")")}


def _layout(db):
    # Include even empty authoritative tables. Unknown populated tables must not
    # silently disappear. FTS shadow tables and indexdb vectors are rebuilt.
    tables = {r[1] for r in db.execute("PRAGMA main.table_list")
              if r[2] == "table" and not r[1].startswith("sqlite_")}
    for name in tables.difference(_JSON_TABLES):
        if not name.isidentifier() or db.execute('SELECT 1 FROM "' + name + '" LIMIT 1').fetchone():
            raise ValueError("存在尚未声明迁移方式的记录")
    if not set(TABLES) <= tables:
        raise ValueError("迁移源缺少基础表或 SQLite 不支持表清单")
    return {name: [list(_columns(db, name)), db.execute("SELECT count(*) FROM " + name).fetchone()[0]]
            for name in _JSON_TABLES if name in tables}


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def export_json(store, path):
    """Export the deauthorized portable copy, one JSON array streamed row by row."""
    path = Path(path).absolute()
    if path.exists() or path.is_symlink():
        raise FileExistsError("导出路径已存在")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".export-", dir=path.parent) as tmp:
        root = Path(tmp)
        info = backup(store, root / "portable")
        file = root / "transfer.json"
        with closing(sqlite3.connect(root / "portable" / "recall.sqlite")) as db, file.open("xb") as out:
            layout = _layout(db)
            out.write(b"[" + _json(dict(format=_JSON_VERSION, schema=info["schema"], tables=layout)) + b"\n")
            for name in layout:
                for row in db.execute("SELECT * FROM " + name + " ORDER BY rowid"):
                    values = [base64.b64encode(v).decode("ascii") if isinstance(v, bytes) else v for v in row]
                    out.write(b"," + _json(values) + b"\n")
            out.write(b"]\n")
        file.chmod(0o600)
        with file.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        os.link(file, path)
    return dict(sha256=digest, schema=info["schema"], counts={k: v[1] for k, v in layout.items()})


def _load_rows(db, src):
    first = src.readline()
    if not first.startswith(b"["):
        raise ValueError("迁移文件缺少版本")
    header = json.loads(first[1:])
    if header["format"] != _JSON_VERSION or header["schema"] != 2:
        raise ValueError("不支持的迁移文件版本")
    layout = header["tables"]
    if (not set(TABLES) <= layout.keys()
            or list(layout) != [name for name in _JSON_TABLES if name in layout]):
        raise ValueError("迁移记录范围不符")
    counts = {}
    for name in _JSON_TABLES:
        if name not in layout:
            continue
        names, count = layout[name]
        columns = _columns(db, name)
        if names != list(columns) or type(count) is not int or count < 0:
            raise ValueError("迁移字段或数量不符")
        statement = "INSERT INTO " + name + " VALUES(" + ",".join("?" for _ in columns) + ")"
        for _ in range(count):
            line = src.readline()
            if not line.startswith(b","):
                raise ValueError("迁移行数不足")
            row = json.loads(line[1:])
            if type(row) is not list or len(row) != len(columns):
                raise ValueError("迁移记录列数不符")
            for i, kind in enumerate(columns.values()):
                if kind == "BLOB" and row[i] is not None:
                    row[i] = base64.b64decode(row[i], validate=True)
            db.execute(statement, row)
        counts[name] = count
    if src.readline() != b"]\n" or src.read(1):
        raise ValueError("迁移文件尾部不符")
    return counts


def restore_json(source, target, encoder, *, sha256):
    """Restore a trusted, externally pinned export only into a fresh offline directory."""
    import library
    from agent_queue import Queue

    target = Path(target).absolute()
    if target.exists() or target.is_symlink():
        raise FileExistsError("恢复目标必须是新目录")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".transfer-", dir=target.parent) as tmp:
        root = Path(tmp) / "trial"
        file = Path(tmp) / "portable.json"
        with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
            if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                raise ValueError("迁移文件不可用")
            with file.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        with file.open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != sha256:
                raise ValueError("迁移文件与外部摘要不一致")
            src.seek(0)
            store = Store(root, None)
            # Only install the local optional schemas. No credentials, threads or providers.
            Queue(store, None, providers={})
            with store.db(True) as db:
                try:
                    counts = _load_rows(db, src)
                except (ValueError, KeyError, TypeError, AttributeError, OverflowError, sqlite3.Error):
                    raise ValueError("迁移记录校验失败") from None
                for note in db.execute("SELECT id,title,body,lane FROM sources"):
                    library.index(db, note)
                # Loading the pinned allow-list fires the local invalidation
                # triggers. This brand-new database has no plans to invalidate.
                # Never scrub an incoming snapshot or relax inspect() checks.
                db.execute("DELETE FROM curator_dirty")
                for name, count in counts.items():
                    if db.execute("SELECT count(*) FROM " + name).fetchone()[0] != count:
                        raise ValueError("迁移后记录数量不符")
        for name in ("recall.sqlite", "vectors.sqlite"):
            (root / name).chmod(0o600)
        info = inspect(root / "recall.sqlite")
        _rebuild(root, encoder, info)
        if target.exists() or target.is_symlink():
            raise FileExistsError(str(target))
        root.rename(target)
    return dict(sha256=sha256, schema=info["schema"], counts=counts)
