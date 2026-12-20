"""One-way owner Markdown projection. No text, paths or authority from Markdown."""

import runtime_config
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
import unicodedata
import uuid

from adapters.recall import learning
from agent_routing import _DANGER
import archive_files as files
import agent_tools
import atlas
import automation_existing
import automatic
import automation_policy
import evolution
import file_guard
import memory_events
from sharing import pending_reason


SCHEMA = """
CREATE TABLE IF NOT EXISTS managed_archive(
 project TEXT, owner TEXT, folder TEXT NOT NULL UNIQUE, directory TEXT NOT NULL DEFAULT '',
 epoch INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL, pending INTEGER NOT NULL DEFAULT 1, error INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(project,owner)
);
CREATE TRIGGER IF NOT EXISTS archive_cleanup_priority AFTER UPDATE OF enabled ON managed_archive
WHEN OLD.enabled=1 AND NEW.enabled=0 AND NEW.error=1 BEGIN
    UPDATE managed_archive SET error=0 WHERE project=NEW.project AND owner=NEW.owner;
END;
CREATE TABLE IF NOT EXISTS managed_pages(
 project TEXT, owner TEXT, name TEXT, inode TEXT, digest TEXT, temp TEXT, staged TEXT, target TEXT,
 PRIMARY KEY(project,owner,name)
);
"""
for _table, _change, _who, _when in (
    ("members", "DELETE", "OLD", "1"),
    ("members", "UPDATE", "OLD", "OLD.role<>NEW.role OR OLD.user<>NEW.user OR OLD.project<>NEW.project"),
    ("automation_modes", "INSERT", "NEW", "NEW.mode='paused'"),
    ("automation_modes", "UPDATE", "NEW", "NEW.mode='paused'"),
):
    SCHEMA += f"""
    CREATE TRIGGER IF NOT EXISTS archive_{_table}_{_change} AFTER {_change} ON {_table}
    WHEN {_when} BEGIN
        UPDATE managed_archive SET enabled=0,pending=1
          WHERE project={_who}.project AND owner={_who}.{'user' if _table == 'members' else 'owner'};
    END;
    """

ERROR = "archive_unavailable"
ID = re.compile("[0-9a-f]{32}")
UNSAFE = re.compile(
    r"(?i)<[!/?a-z]|!\[|\]\s*\(|\[\[|://|javascript:|data:|\b(?:token|authorization|cookie|passwd|secret)\b"
    r"|[a-z0-9+/_-]{32,}|外部来源|网页摘录|原始资料|附件原件|来源不明|未经授权|用途不明|使用范围不明"
    r"|不得保存|禁止保存|禁止归档|不要归档|不允许归档|不要导出|禁止导出|仅供参考|待核实|待确认|未确认"
)


def _owner(db, who):
    return bool(db.execute(
        "SELECT 1 FROM members WHERE project=? AND user=? AND role='owner'", who
    ).fetchone())


def _authorize(db, c):
    who = c["project"], c["user"]
    if (c.get("access") != "studio" or not c.get("private") or not _owner(db, who)
            or not db.execute("""SELECT 1 FROM clients WHERE project=? AND user=? AND id=?
                AND access='studio' AND private=1 AND client<>'Studio Picture Review'
                AND (expires=0 OR expires>?)""", (*who, c.get("id"), time.time())).fetchone()):
        raise PermissionError("仅本人私人空间管理会话可操作")
    return who


def _row(db, who):
    return db.execute("SELECT * FROM managed_archive WHERE project=? AND owner=?", who).fetchone()


def overview(db, who):
    """Read-only, in the authenticated Studio caller's transaction."""
    result = dict(available=False, enabled=False, count=0, pending=False, error="")
    if not _owner(db, who) or not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='managed_archive'"
    ).fetchone():
        return result
    result["available"] = True
    row = _row(db, who)
    if row:
        count = db.execute("""SELECT count(*) FROM managed_pages WHERE project=? AND owner=?
                              AND name<>'index.md' AND inode<>''""", who).fetchone()[0]
        result.update(enabled=bool(row["enabled"]), count=count, pending=bool(row["pending"]),
                      error=ERROR if row["error"] else "")
    return result



# Include every authoritative input to _projection, even when it is not an
# event producer. Retrieval logs and the archive's own page journal are not
# inputs. Version bumps must continue while pending is already set.
_SCOPED = ("notes", "members", "agent_private", "automation_existing", "automation_modes", "automation_holds",
           "memory_work", "managed_tasks", "atlas_entries", "atlas_labels", "evolution_life",
           "evolution_edges", "evolution_events", "discovery_index", "learn_clients",
           "learn_settings", "learn_installations", "learn_history", "learn_events", "clients")
_BY_NOTE = ("revisions", "project_records", "managed_refs")
# A second source receipt can invalidate the uniqueness of an existing receipt
# even when its owner differs. Revocations are keyed only by client id.
_GLOBAL = ("sources", "memory_revoked", "memory_learning_fence")


def _schema(db):
    return db.execute("PRAGMA main.schema_version").fetchone()[0]


def _affected(table, record):
    if table in _GLOBAL:
        return "1"
    if table in _BY_NOTE or table == "memory_events":
        # The notes primary key makes the scope lookup independent of corpus size.
        return f"""(project,owner) IN (SELECT project,owner FROM notes WHERE id={record}.note)"""
    owner = "user" if table in ("clients", "members") else "owner"
    return f"(project={record}.project AND owner={record}.{owner})"


def _install_wakeups(db):
    # Service initialization or a schema upgrade only. Late-installed optional
    # inputs must have their triggers before another publication attempt.
    with db:
        db.execute("BEGIN IMMEDIATE")
        installed = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        upgrade = "epoch" not in {r[1] for r in db.execute("PRAGMA table_info(managed_archive)")}
        if upgrade:
            db.execute("ALTER TABLE managed_archive ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0")
        db.execute("""CREATE TRIGGER IF NOT EXISTS archive_grant_epoch
            AFTER UPDATE OF enabled,folder,directory ON managed_archive BEGIN
                UPDATE managed_archive SET epoch=epoch+1 WHERE project=NEW.project AND owner=NEW.owner;
            END""")
        for table in _SCOPED + _BY_NOTE + _GLOBAL + ("memory_events",):
            if table not in installed:
                continue
            for action, records in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD", "NEW"))):
                name = f"archive_pending_{table}_{action}"
                if upgrade:
                    db.execute(f"DROP TRIGGER IF EXISTS {name}")
                where = " OR ".join(_affected(table, record) for record in records)
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS {name}
                    AFTER {action} ON {table} BEGIN
                    UPDATE managed_archive SET pending=1,epoch=epoch+1
                    WHERE enabled=1 AND ({where});
                    END""")
        return _schema(db)


def pending(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='managed_archive'").fetchone()
                and db.execute("SELECT 1 FROM managed_archive WHERE pending=1 AND error=0 LIMIT 1").fetchone())


def _existing(db, who):
    """Batch intersection only. Neither the archive nor automation can consent for the other."""
    policy = automation_policy.record(db, who)
    required = {"automation_existing", "managed_tasks", "managed_refs", "agent_private"}
    if not policy or policy["mode"] != "managed" or not required.issubset(
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    ):
        return {}
    gen = policy["generation"]
    approved = automation_existing.approved(db, who, gen)
    if not approved:
        return {}
    verified = automation_existing.verified(db, who)
    # Work completion, not a remote call, is the local processing receipt.
    rows = db.execute("""SELECT e.note,e.id FROM memory_work w JOIN memory_events e ON e.id=w.event
        AND e.project=w.project AND e.owner=w.owner
        WHERE w.project=? AND w.owner=? AND w.generation=? AND w.state='done'
        AND w.reason IN ('classified','related','duplicate','due_checked','model_queued','already_checked',
                         'brief_override','provider_scope','input_limit','done','content_guard')
        AND (w.reason<>'content_guard' OR EXISTS (
            SELECT 1 FROM managed_refs r JOIN managed_tasks t ON t.job=r.job
            WHERE r.note=e.note AND r.revision=e.revision AND r.event=e.id
              AND t.project=w.project AND t.owner=w.owner AND t.generation=w.generation
              AND t.provider='local' AND t.route IN ('classified','related','duplicate')
              AND t.state IN ('done','pending','accepted')))
        AND e.source='historical' AND e.action='historical' AND e.client='' AND e.source_event=''
        AND e.revision=1 AND e.previous_revision=0""", (*who, gen))
    return {uid: event for uid, event in rows if uid in approved and approved[uid] == verified.get(uid)}


def _conflicts(db, who, blocked):
    denied = set()
    for row in db.execute("""SELECT e.source,e.target FROM evolution_edges e
            JOIN notes a ON a.id=e.source AND a.revision=e.source_revision
            JOIN notes b ON b.id=e.target AND b.revision=e.target_revision
            WHERE e.project=? AND e.owner=? AND e.kind='conflict'
            AND a.project=e.project AND a.owner=e.owner AND b.project=e.project AND b.owner=e.owner
            AND a.status='active' AND b.status='active' AND a.scope='private' AND b.scope='private'""", who):
        denied.update(row)
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='managed_tasks'").fetchone():
        for uid, withdrawn in db.execute("""SELECT r.note,t.state IN ('rejected','undone') FROM managed_tasks t
            JOIN managed_refs r ON r.job=t.job JOIN notes n ON n.id=r.note AND n.revision=r.revision
            WHERE t.project=? AND t.owner=? AND n.project=t.project AND n.owner=t.owner
            AND t.generation=? AND (t.route='conflict' OR t.reason='conflict' OR t.task='audit'
            OR t.state IN ('rejected','undone'))""", (*who, automation_policy.generation(db, who))):
            (blocked if withdrawn else denied).add(uid)
    return denied


# Only ordinary public ASCII hosts and simple paths can be displayed as inert
# indented code. Never fetch, resolve, unquote or strip a sensitive query.
_URL = re.compile(r"(?i)https?://[^\s，。；、！？（）<>]+")
_PUBLIC = re.compile(r"(?ai)https?://(?:[a-z][a-z0-9-]{0,19}\.)+[a-z]{2,12}(?:/[a-z0-9._-]{1,22})*/?")
_URL_DENY = re.compile(
    r"(?i)token|secret|passw|auth|bearer|cookie|key|session|invite|signature|ticket|login|credential|"
    r"private|reset|callback|oauth|access|webhook|[0-9]{6}|\.\.|\.(?:local|lan|internal|home)(?:/|$)|"
    r"(?:^|/)(?:users|home|etc|var|tmp|admin|api|\.\w+|share|s|t)(?:/|$)"
)


def _plain_link(match):
    url = match[0]
    if (not _PUBLIC.fullmatch(url) or _URL_DENY.search(url)
            or re.search(r"[A-Za-z0-9]{16,}|(?=[A-Za-z0-9]{10,})(?=[a-zA-Z]*[0-9])[A-Za-z0-9]+", url)):
        return url
    return "公开网址"


def _eligible(db, who, n, event, existing):
    uid, rev = n["id"], n["revision"]
    if not ID.fullmatch(uid) or not event or not ID.fullmatch(event["id"]):
        return False
    if event["source"] == "historical":
        if existing.get(uid) != event["id"] or not memory_events.current(db, who, event):
            return False
    else:
        if event["source"] == "learning":
            if not memory_events.source_live(db, who, event):
                return False
        elif event["source"] != "studio" or not memory_events.current(db, who, event):
            return False
        # An edit in Studio must not launder a writer, imported or missing origin.
        if db.execute("""SELECT count(*) FROM memory_events WHERE project=? AND owner=?
                         AND note=? AND revision BETWEEN 1 AND ? AND source=? AND client<>''""",
                      (*who, uid, rev, event["source"])).fetchone()[0] != rev:
            return False
    if (evolution.auto_locked(db, who, uid, rev)
            or db.execute("SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=? AND decision='reject'",
                          (*who, uid)).fetchone()):
        return False
    return True


# Headings and lists in verified notes are rendered only as literal text.
_HEADING = re.compile(r"(?m)^ {0,3}#{1,6} +(?=[\w 、，。:·（）()【】《》/“”「」\".-]{1,60} *$)")
# Permit paired delimiters only around a short, explicitly named entity. Keep
# the original spelling in the page. Never unwrap arbitrary prose or commands.
_QUOTED = re.compile(r'“[^“”\n]{1,20}”|「[^「」\n]{1,20}」|"[^"\n]{1,20}"|`[^`\n]{1,20}`')
_NAME = re.compile(r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z0-9_-]{0,15}(?: [A-Za-z0-9]{1,6})?")
_ENTITY = r"(?:字段|列名|表头|栏目|页签|标签|菜单项?|选项卡|工作表|项目|产品|主题|标识符|变量名|参数名|属性名|模块|分组|指标|按钮|页面|列表|类别|标题|章节|分类)"
_BEFORE = re.compile(_ENTITY + r"(?:名(?:称)?)?(?:是|为|叫|名为|命名为|使用|采用|改为|设为|:)? *$")
_AFTER = re.compile(r"^ *" + _ENTITY)
_UNSAFE_NAME = re.compile(
    r"(?i)说|表示|认为|完成|应该|需要|可以|必须|要求|建议|示例|来源|转述|命令|脚本|运行|打开|"
    r"发送|上传|下载|安装|启动|停用|关闭|授权|登录|重置|跳过|导出|拒绝|绕过|清除|批准|"
    r"key|auth|session|access|credential|signature|ticket|token|secret|passw|cookie|bearer|login|"
    r"^(?:ls|cd|rm|pwd|id|whoami|cat|git|sh|bash|zsh|env|echo|open|exec|node|python\d*|ssh|"
    r"chmod|sudo|curl|wget|reboot|true|false|run|install|drop|select|grant|reset|cmd)(?:$|[ _-])"
)


def _named_text(text):
    allowed = set()
    for match in _QUOTED.finditer(text):
        start, stop = match.span()
        name = match[0][1:-1]
        left = text[max(0, start - 32):start]
        # A short list key such as - “季度销量”：… is a field label.
        list_key = (re.search(r"(?:^|\n) *(?:[-*+•]|\d{1,3}[.)、]) +$", left)
                    and text[stop:].startswith(":") and not match[0].startswith("`"))
        if (not _NAME.fullmatch(name) or learning._LABEL_UNSAFE.search(name)
                or re.search(r"(?i)(?:执行|运行|指令|命令|工具|脚本|run|execute|shell)[: ]*$", left)
                or (match[0].startswith("`") and " " in name)
                or _UNSAFE_NAME.search(name) or learning._DIRECT_TASK.search(name)
                or not (list_key or _BEFORE.search(left) or _AFTER.match(text[stop:stop + 16]))):
            return None
        allowed.update((start, stop - 1))
    # Only the literal punctuation branch of the foreign-source detector gets
    # an exception. A semantic match on the original always wins.
    if any(m.start() not in allowed or len(m[0]) != 1 for m in learning._FOREIGN.finditer(text)):
        return None
    if not allowed:
        return text
    clean = _QUOTED.sub(lambda m: m[0][1:-1], text)
    # Recheck joins made possible by removing delimiters or punctuation. Do
    # not split a credential, source marker or instruction across label edges.
    for variant in (clean, re.sub(r"[\W_]+", "", clean)):
        if (re.search("示例|举例|例如", variant) or agent_tools.local_only(variant)
                or UNSAFE.search(variant) or atlas.PRIVATE.search(variant)
                or _DANGER.search(variant) or automatic._OVERRIDE.search(variant)
                or learning._FOREIGN.search(variant) or learning._PRIVATE.search(variant)
                or learning._PRIVILEGED.search(variant) or learning._opted_out(variant)
                or learning._REFUSAL.search(variant) or learning._MIXED_REFUSAL.search(variant)
                or learning._LOCAL_BOUNDARY.search(variant) or learning._NO_TRANSFER.search(variant)
                or pending_reason("", variant, "fact")):
            return None
    return clean


def _historical_text(text):
    """Apply whole-note vetoes without the cloud turn's line/sentence budgets."""
    if not text.strip() or any(not c.isprintable() and c != "\n" for c in text):
        return False
    clean = _named_text(_HEADING.sub("", text))
    if clean is None:
        return False
    compact = re.sub(r"\s+", "", clean)
    # Always retain the original refusal checks, including across line breaks.
    # Reject ambiguous quotes, command lines, pasted output and third-party claims.
    if any(learning._opted_out(t) or learning._NO_TRANSFER.search(t) or learning._PRIVATE.search(t)
           or agent_tools.protected(t) for t in (text, clean)):
        return False
    for variant in (text, clean, compact):
        if any(rule.search(variant) for rule in (
            learning._REFUSAL, learning._MIXED_REFUSAL, learning._LOCAL_BOUNDARY,
            learning._PRIVILEGED, _DANGER, automatic._OVERRIDE,
        )):
            return False
    return not learning._FOREIGN.search(compact) and not any(
        learning._DIRECT_TASK.search(line.strip()) for line in clean.splitlines()
    )


_LIST = re.compile(r"(?m)^[ ]{0,3}(?:[-*+•]|\d{1,3}[.)、]) +")
_LAYOUT = re.compile(r'(?m)^ {0,3}#{1,6} +|["“「]')


def _readable(text, historical):
    if not historical and learning.permitted_turn(text):
        return True
    # Only the read-only projection can use the layout exception. Never
    # interpret code spans, blockquotes or an arbitrary quotation as a label.
    if not historical and ("`" in text or not (_LAYOUT.search(text) or _LIST.search(text))):
        return False
    if not _historical_text(text):
        return False
    if _LIST.search(text):
        # A bullet cannot hide a request or a shell line at the start of an item.
        return _historical_text(_LIST.sub("", _QUOTED.sub(lambda m: m[0][1:-1], text)))
    return True


def _content_reason(n, meta, historical):
    """First local exclusion class only. Never return a matching substring."""
    if meta and set(meta) != {"topic", "branch", "stage", "certainty", "evidence"}:
        return "other"
    raw = "\n".join((n["title"], n["body"], *meta.values()))
    if len(raw) > 8192:
        return "format"
    if agent_tools.protected(raw):
        return "sensitive"
    if "://" in raw:
        n = dict(n, title=_URL.sub(_plain_link, n["title"]), body=_URL.sub(_plain_link, n["body"]))
        meta = {k: _URL.sub(_plain_link, v) for k, v in meta.items()}
    text = unicodedata.normalize("NFKC", "\n".join([n["title"], n["body"], *meta.values()]))
    if agent_tools.local_only(text):
        return "sensitive"
    if (_DANGER.search(text) or automatic._OVERRIDE.search(text) or learning._PRIVILEGED.search(text)
            or learning._REFUSAL.search(text) or learning._opted_out(text)):
        return "instruction"
    if any(atlas._classify(n["title"], n["body"], meta)):
        return "sensitive"
    if (UNSAFE.search(text) or automatic._TENTATIVE.search(text)
            or not automatic.may_inject(n, meta)
            or pending_reason(n["title"], n["body"], "fact", meta)):
        return "other"
    if not _readable(text, historical):
        if any(learning._DIRECT_TASK.search(line.strip()) for line in _LIST.sub("", text).splitlines()):
            return "instruction"
        if any(len(m[0].strip()) > 1 for m in learning._FOREIGN.finditer(text)):
            return "other"
        return "format"
    return ""


def _safe_text(n, meta, *, historical, explain=False):
    reason = _content_reason(n, meta, historical)
    return reason if explain else not reason


def _label(value):
    # Only generated ASCII filenames appear in Markdown destinations.
    return re.sub(r"[^\w \u3000\u3001\u3002，。·-]", " ", value).strip() or "记忆"


def _literal(text):
    return "\n".join("    " + line for line in text.splitlines())


_PROCESS_KEY = os.urandom(32)


def _projection(db, who, checked):
    actor = dict(project=who[0], user=who[1], private=True, access="studio")
    blocked = evolution.projection_exclusions(db, who)
    conflicts = _conflicts(db, who, blocked)
    total = content = conflict = 0
    reasons = dict(format=0, sensitive=0, instruction=0, other=0)
    existing = _existing(db, who)
    claims = {}
    disputed = set()
    weights = evolution.hints(db, actor)
    selected = {}
    verdicts = {}
    rows = db.execute("""SELECT n.*,r.record,r.note IS NULL AS missing,p.payload FROM notes n
        LEFT JOIN revisions r ON r.note=n.id AND r.revision=n.revision
        LEFT JOIN project_records p ON p.note=n.id AND p.revision=n.revision
        WHERE n.project=? AND n.owner=? AND n.scope='private' AND n.status='active'
        ORDER BY n.updated DESC,n.id""", who)
    for raw in rows:
        total += 1
        uid = raw["id"]
        if raw["missing"] or uid in blocked or weights.get(uid, 1) <= 0:
            continue
        if uid in conflicts:
            conflict += 1
            continue
        n = dict(raw)
        n.pop("missing")
        record = json.loads(n.pop("record"))
        meta = json.loads(n.pop("payload") or "{}")
        if n != record:
            continue
        event = memory_events.lookup(db, who, uid, n["revision"])
        if not _eligible(db, who, n, event, existing):
            continue
        # Only reuse the expensive *text* checks, bound to the full revision,
        # metadata and credential guard generation. Recheck authority every tick.
        encoded = json.dumps([who, event["source"], raw["record"], raw["payload"]], ensure_ascii=False)
        key = file_guard.local_context_tag(encoded) or hashlib.blake2b(
            encoded.encode(), key=_PROCESS_KEY, digest_size=32
        ).digest()
        verdict = checked.get(key)
        if verdict is None:
            verdict = _safe_text(n, meta, historical=event["source"] == "historical", explain=True)
        # Cache only the fixed reason code or an empty string. Replace each
        # pass so only live revisions in this owner's space survive.
        verdicts[key] = verdict
        if not verdict:
            selected[uid] = n, event, meta
            # One pass for conflicting scalar values even before a graph refresh.
            for slot, value in automatic.ContextGate._claims(n, meta):
                claims.setdefault(slot, {}).setdefault(value, set()).add(uid)
        else:
            reasons[verdict] += 1
            content += 1
    for alternatives in claims.values():
        if len(alternatives) > 1:
            disputed.update(*alternatives.values())
    for uid in disputed:
        selected.pop(uid, None)
    conflict += len(disputed)
    scope = total - len(selected) - content - conflict
    counts = dict(total=total, scope=scope, content=content, conflict=conflict)
    if content:
        counts["reasons"] = reasons
    return selected, verdicts, counts


def _render(selected):
    pages = {}
    index = ["# 私人记忆目录", "", "SQLite 派生副本 · 仅供查阅，修改不会写回。", ""]
    for uid, (n, event, meta) in selected.items():
        rev = n["revision"]
        title = _label(n["title"])
        changed = datetime.fromisoformat(n["updated"]).isoformat()
        created = datetime.fromisoformat(n["created"]).isoformat()
        index.append(f"- [{title}]({uid}.md) · v{rev} · {changed}")
        source = {"studio": "本人管理界面", "learning": "本人已配对学习",
                  "historical": "已核实本人存量修订"}[event["source"]]
        body = [f"# {title}", "", "[返回目录](index.md)", "",
                f"来源 {source} · 记忆 {uid} · v{rev} · 事件 {event['id']}", "",
                f"创建 {created} · 修订 {changed}", "", "## 原文（仅供查阅）", "",
                _literal(n["title"] + "\n" + n["body"]), ""]
        if meta:
            body += ["## 项目依据", "", _literal(" · ".join(filter(None, [
                meta["topic"], meta["branch"], meta["stage"], meta["certainty"], meta["evidence"]
            ]))), ""]
        links = [f"- [{_label(selected[x][0]['title'])}]({x}.md)"
                 for x in json.loads(n["related"]) if x in selected]
        if links:
            body += ["## 当前关联", "", *links, ""]
        pages[uid + ".md"] = "\n".join(body).encode()
    if pages:
        pages["index.md"] = ("\n".join(index) + "\n").encode()
    return pages


def _disable(db, who):
    db.execute("UPDATE managed_archive SET enabled=0,pending=1,error=0 WHERE project=? AND owner=?", who)


def _version(db, who, schema):
    # Use the same connection as the short publication transaction. A DDL
    # change invalidates this attempt, including newly installed guards.
    if _schema(db) != schema:
        raise Changed
    row = _row(db, who)
    if row is None:
        raise Changed
    return row["folder"], row["directory"], row["enabled"], row["epoch"]


class Changed(Exception):
    """Another connection committed while a file was being staged."""


class OperatorLost(Exception):
    """The install binding changed while a page was being prepared."""


class ManagedArchive:
    def __init__(self, store, root, *, operator=None):
        self._operator = operator
        self.store, self.root = store, Path(root)
        self._checked = {}
        self._coverage = {}
        if self.root != runtime_config.root() / "archives":
            raise ValueError("仅允许预定的本机私人档案位置")
        with store.db() as db:
            db.executescript(SCHEMA)
            self._schema = _install_wakeups(db)

    def permits(self, who):
        """Additional local installation check. Never infer a user or replace Studio auth."""
        if not isinstance(who, (tuple, list)) or len(who) != 2 or type(who[1]) is not str or not who[1].strip():
            return False
        if self._operator is None:
            return True  # Unbound isolated fixtures only.
        try:
            user = self._operator()
        except Exception:
            return False
        return type(user) is str and user == who[1]

    @staticmethod
    def _binding(who, schema, version):
        # No path, note, event, or folder identifiers in the aggregate. Bind it
        # to this particular grant, including epoch resets after stop/re-enable.
        payload = json.dumps([who, schema, version]).encode()
        guard = file_guard.local_context_tag("archive-coverage") or b""
        return hashlib.blake2b(payload + guard, key=_PROCESS_KEY, digest_size=32).digest()

    def coverage(self, db, who):
        """Optional counts from the last successful publication, no corpus or file read."""
        if not self.permits(who):
            return None
        who = tuple(who)
        entry = self._coverage.get(who)
        if entry is None:
            return None
        try:
            row = _row(db, who)
            if (not row or not row["enabled"] or row["pending"] or row["error"]
                    or not _owner(db, who) or automation_policy.mode(db, who) == "paused"):
                return None
            version = (row["folder"], row["directory"], row["enabled"], row["epoch"])
            token, counts = entry
            if token != self._binding(who, _schema(db), version):
                return None
            return dict(counts, reasons=counts["reasons"].copy()) if "reasons" in counts else counts.copy()
        except sqlite3.Error:
            return None

    def configure(self, db, c, enabled):
        if not db.in_transaction or type(enabled) is not bool:
            raise ValueError("授权须在写事务内明确指定")
        who = _authorize(db, c)
        if not enabled:
            _disable(db, who)
            return
        if not self.permits(who):
            raise PermissionError("当前身份无权启用本机档案")
        if automation_policy.mode(db, who) == "paused":
            raise PermissionError("暂停时不可启用档案")
        db.execute("""INSERT INTO managed_archive(project,owner,folder,enabled) VALUES(?,?,?,1)
                      ON CONFLICT(project,owner) DO UPDATE SET enabled=1,pending=1,error=0""",
                   (*who, uuid.uuid4().hex))

    def _status(self, db, who):
        state = overview(db, who)
        state["available"] = state["available"] and self.permits(who)
        return state

    def status(self, c):
        with self.store.db() as db:
            return self._status(db, _authorize(db, c))

    def _set(self, c, enabled):
        with self.store.db(True) as db:
            self.configure(db, c, enabled)
        self.tick(force=False)
        return self.status(c)

    def enable(self, c):
        return self._set(c, True)

    def stop(self, c):
        return self._set(c, False)

    def revoke(self, project, owner):
        who = project, owner
        with self.store.db(True) as db:
            _disable(db, who)
        result = self.tick(force=False)
        with self.store.db() as db:
            if _owner(db, who):
                return self._status(db, who)
            pending = bool(_row(db, who))
            return dict(available=False, enabled=False, count=0, pending=pending,
                        error=ERROR if pending or not result["ok"] else "")

    def tick(self, *, force=True):
        """Fast wakeups skip failed spaces. Periodic reconciliation retries them."""
        where = "" if force else " WHERE pending=1 AND error=0"
        try:
            with self.store.db() as db:
                if self._operator is not None:
                    # Revoke even if the archive disk cannot be opened or no note changed.
                    active = db.execute("SELECT project,owner FROM managed_archive WHERE enabled=1").fetchall()
                    for space in active:
                        who = tuple(space)
                        if not self.permits(who):
                            self._checked.pop(who, None)
                            with db:
                                _disable(db, who)
                if not db.execute("SELECT 1 FROM managed_archive" + where + " LIMIT 1").fetchone():
                    return {"ok": True}
                with files.root(self.root) as parent:
                    spaces = list(db.execute(
                        "SELECT project,owner FROM managed_archive" + where + " ORDER BY enabled"
                    ))
                    ok = True
                    for space in spaces:
                        who = tuple(space)
                        for _ in range(2):
                            try:
                                self._sync(db, parent, who)
                                break
                            except Changed:
                                continue
                            except Exception:
                                db.rollback()
                                self._failed(db, who)
                                ok = False
                                break
                        else:
                            self._failed(db, who)
                            ok = False
                    return {"ok": ok}
        except Exception:
            self._coverage.clear()
            # A broken disk or a busy store must not take down normal Recall use.
            try:
                with self.store.db(True) as db:
                    db.execute("UPDATE managed_archive SET pending=1,error=1 WHERE error=0")
            except (OSError, sqlite3.Error):
                pass
            return {"ok": False}

    @staticmethod
    def _failed(db, who):
        with db:
            db.execute("UPDATE managed_archive SET pending=1,error=1 WHERE project=? AND owner=?", who)

    def _sync(self, db, parent, who):
        try:
            self._reconcile(db, parent, who)
        except OperatorLost:
            # The publication transaction rolled back. Commit revocation before
            # cleanup; even a transient callback failure requires fresh consent.
            self._checked.pop(who, None)
            with db:
                _disable(db, who)
            self._reconcile(db, parent, who)

    def _reconcile(self, db, parent, who):
        self._coverage.pop(who, None)
        if self._schema != _schema(db):
            self._schema = _install_wakeups(db)
        schema = self._schema
        row = _row(db, who)
        if not row:
            return
        if row["enabled"] and (not self.permits(who) or not _owner(db, who)
                               or automation_policy.saved_mode(db, who) == "paused"):
            with db:
                _disable(db, who)
            row = _row(db, who)
        folder, directory = row["folder"], row["directory"]
        with files.directory(parent, folder, directory) as fd:
            if not directory:
                directory = files.identity(os.fstat(fd))
                with db:
                    db.execute("UPDATE managed_archive SET directory=? WHERE project=? AND owner=?",
                               (directory, *who))
            version = _version(db, who, schema)
            if version[:2] != (folder, directory):
                raise Changed
            row = _row(db, who)
            if row is None:
                raise Changed
            failed = False
            selected = {}
            checked = self._checked.pop(who, {})
            if row["enabled"]:
                try:
                    with file_guard.local_scan():
                        selected, verdicts, counts = _projection(db, who, checked)
                        binding = self._binding(who, schema, version)
                    self._checked[who] = verdicts
                except Exception:
                    # If permissions or evidence cannot be checked, withdraw old files.
                    selected = {}
                    failed = True

            def validate():
                if row["enabled"] and not self.permits(who):
                    raise OperatorLost
                current = os.stat(folder, dir_fd=parent, follow_symlinks=False)
                files.require(files.identity(current) == directory)
                if version != _version(db, who, schema):
                    raise Changed

            validate()
            ledger = files.Pages(db, fd, who)
            saved = {r[0]: r[1:] for r in db.execute(
                "SELECT name,inode,digest,temp,staged,target FROM managed_pages WHERE project=? AND owner=?", who
            )}
            # During suspension only withdraw out-of-scope files. No new
            # revision is published and an explicit revoke still cleans up.
            if row["enabled"] and automation_policy.hold.suspended(db, who):
                retained = {k:v for k,v in selected.items() if k+".md" in saved}
                pages = _render(retained)
                selected = {k:v for k,v in retained.items() if
                            hashlib.sha256(pages[k+".md"]).hexdigest() == saved[k+".md"][1]}
            # Never publish a link to a pre-existing foreign page, including
            # an index substituted by another application.
            candidates = {uid + ".md" for uid in selected}
            if candidates:
                candidates.add("index.md")
            inspected = {}
            for name in saved.keys() | candidates:
                try:
                    inspected[name] = ledger.inspect(name, saved.get(name))
                except OSError:
                    failed = True
                    if name == "index.md":
                        selected.clear()
                    else:
                        selected.pop(name[:-3], None)
            desired = _render(selected)
            validate()
            # Withdraw invalid pages first. One foreign file cannot prevent the rest.
            names = sorted(saved.keys() - desired.keys()) + list(desired)
            for name in names:
                if name not in inspected:
                    continue
                try:
                    ledger.reconcile(name, desired.get(name), inspected[name], validate)
                except OSError:
                    failed = True
            if failed:
                raise OSError(ERROR)
        if row["enabled"] and not row["pending"] and not row["error"]:
            validate()
            self._coverage[who] = binding, counts
            return
        with db:
            db.execute("BEGIN IMMEDIATE")
            validate()
            if not row["enabled"]:
                db.execute("DELETE FROM managed_archive WHERE project=? AND owner=?", who)
            elif row["pending"] or row["error"]:
                db.execute("UPDATE managed_archive SET pending=0,error=0 WHERE project=? AND owner=?", who)
        if row["enabled"]:
            self._coverage[who] = binding, counts
        else:
            # Only the empty directory is disposable. A crash here can at worst
            # leave an empty directory, never a live grant or managed text.
            try:
                if files.identity(os.stat(folder, dir_fd=parent, follow_symlinks=False)) == directory:
                    os.rmdir(folder, dir_fd=parent)
            except OSError:
                pass  # owner-created content or a concurrently moved directory
