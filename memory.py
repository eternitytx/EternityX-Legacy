"""Recall's project store. A credential, never a request body, defines the caller."""

import datetime as dt
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from pathlib import Path

import numpy as np

from adapters.recall.client import blocked, safe_turn
from file_guard import local_scan
from file_guard import known
from ranking import VectorIndex, feature_cache, fragments, rank, require_reader, terms
from sharing import decide, pending_reason
import library
import automation_policy
import memory_events
import dossier
import review


def secret(text):
    return blocked(text) or known(text)


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def new_id():
    return uuid.uuid4().hex


class Encoder:
    def __init__(self, model):
        from llama_cpp import Llama

        self.name = Path(model).name
        with open(model, "rb") as f:
            self.key = "chunks3-" + hashlib.file_digest(f, "sha256").hexdigest()
        self.lock = threading.Lock()
        self.llm = Llama(
            model_path=str(model),
            embedding=True,
            n_ctx=512,
            n_batch=512,
            n_threads=2,
            n_threads_batch=2,
            n_gpu_layers=0,
            verbose=False,
        )
        self.dims = len(self.encode("启动检查"))

    def encode(self, text):
        with self.lock:
            tokens = self.llm.tokenize(text.encode(), add_bos=False)
            vec = np.asarray(
                self.llm.embed(self.llm.detokenize(tokens[:490]).decode(errors="ignore") or "。"),
                dtype="<f4",
            )
            if vec.ndim != 1 or not np.isfinite(vec).all():
                raise ValueError("模型需要输出一维向量")
            return vec / max(float(np.linalg.norm(vec)), 1e-8)


class Store:
    def __init__(self, root, encoder):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.encoder = encoder
        self.features = feature_cache()
        self.vectors = VectorIndex()
        self.search_gate = threading.Lock()
        # Access only under search_gate. No text, retrieval results or permissions.
        self.checked_context = OrderedDict()
        with self.db() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS clients(
              id TEXT PRIMARY KEY,hash TEXT UNIQUE,project TEXT,user TEXT,client TEXT,
              access TEXT,private INTEGER,auto INTEGER,expires REAL,created TEXT);
            CREATE TABLE IF NOT EXISTS network_grants(
                client_id TEXT PRIMARY KEY NOT NULL REFERENCES clients(id) ON DELETE CASCADE);
            CREATE TRIGGER IF NOT EXISTS forget_network_key AFTER DELETE ON clients
              BEGIN DELETE FROM network_grants WHERE client_id=old.id; END;
            CREATE TABLE IF NOT EXISTS notes(
              id TEXT PRIMARY KEY,project TEXT,owner TEXT,client TEXT,title TEXT,body TEXT,
              kind TEXT,scope TEXT,status TEXT,related TEXT,revision INTEGER,created TEXT,
              updated TEXT,idem TEXT,origin TEXT, UNIQUE(project,owner,client,idem));
            CREATE INDEX IF NOT EXISTS active ON notes(project,status,owner,scope);
            CREATE INDEX IF NOT EXISTS retrieval ON notes(project,status,id,owner,scope,revision);
            CREATE TABLE IF NOT EXISTS revisions(
              note TEXT,revision INTEGER,record TEXT,actor TEXT,PRIMARY KEY(note,revision));
            CREATE TABLE IF NOT EXISTS calls(
              id TEXT PRIMARY KEY,project TEXT,user TEXT,client TEXT,at TEXT,query TEXT,hits TEXT);
            CREATE INDEX IF NOT EXISTS timeline ON calls(project,user,at);
            CREATE TABLE IF NOT EXISTS retrieval_traces(
              call_id TEXT PRIMARY KEY, statistics TEXT NOT NULL);
            CREATE TRIGGER IF NOT EXISTS forget_retrieval_trace AFTER DELETE ON calls
              BEGIN DELETE FROM retrieval_traces WHERE call_id=old.id; END;
            CREATE VIRTUAL TABLE IF NOT EXISTS keywords USING fts5(id UNINDEXED,tokens);
            CREATE TABLE IF NOT EXISTS prefs(user TEXT,project TEXT,value TEXT,PRIMARY KEY(user,project));
            CREATE TABLE IF NOT EXISTS indexdb.vectors(id TEXT PRIMARY KEY,model TEXT,rev INTEGER,v BLOB);
            CREATE INDEX IF NOT EXISTS indexdb.vector_metadata ON vectors(id,model,rev,length(v));
            CREATE TABLE IF NOT EXISTS members(project TEXT,user TEXT,role TEXT,created TEXT,
              PRIMARY KEY(project,user));
            CREATE UNIQUE INDEX IF NOT EXISTS space_owner ON members(project) WHERE role='owner';
            PRAGMA user_version=2;
            """)
            import project_discovery, project_briefs

            db.executescript(dossier.SCHEMA + project_discovery.SCHEMA + project_briefs.SCHEMA)
            db.executescript(review.SCHEMA + automation_policy.SCHEMA + memory_events.SCHEMA)
            library.initialize(db)
            import image_library

            db.executescript(image_library.SCHEMA)
            import atlas, evolution, adaptation

            db.executescript(atlas.SCHEMA + evolution.SCHEMA + adaptation.SCHEMA)
            for row in db.execute("""SELECT project,user,MIN(created) t FROM clients
                 GROUP BY project,user ORDER BY t""").fetchall():
                if db.execute(
                    "SELECT 1 FROM members WHERE project=? AND user=?", (row[0], row[1])
                ).fetchone():
                    continue
                other = db.execute("SELECT 1 FROM members WHERE project=?", (row[0],)).fetchone()
                db.execute(
                    "INSERT INTO members VALUES(?,?,?,?)",
                    (row[0], row[1], "member" if other else "owner", row[2]),
                )
        if encoder is not None:
            self.reindex()

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.root / "recall.sqlite", timeout=8)
        db.row_factory = sqlite3.Row
        try:
            db.execute("ATTACH DATABASE ? AS indexdb", (str(self.root / "vectors.sqlite"),))
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    def issue(
        self,
        user,
        project,
        client,
        access="read",
        private=False,
        auto=False,
        ttl=0,
        *,
        register=True,
        network=False,
    ):
        if not all(
            isinstance(v, str)
            and re.fullmatch(r"[\w. @-]{1,64}", v)
            and v.strip()
            and v.strip() == v
            and not known(v)
            for v in [user, project, client]
        ):
            raise ValueError("名称只允许中英文、数字、空格和 . @ _ -")
        if access not in ("read", "write", "studio", "ticket"):
            raise ValueError("未知授权")
        if (access == "write" and not private) or (auto and access != "write"):
            raise ValueError("授权组合无效")
        if network and access not in ("read", "write"):
            raise PermissionError("Studio 身份不能用于网络接口")
        key = "rka_" + secrets.token_urlsafe(33) if network else secrets.token_urlsafe(36)
        uid = new_id()
        with self.db(True) as db:
            if not db.execute(
                "SELECT 1 FROM members WHERE project=? AND user=?", (project, user)
            ).fetchone():
                if not register:
                    raise PermissionError("未获该项目授权")
                other = db.execute("SELECT 1 FROM members WHERE project=?", (project,)).fetchone()
                db.execute(
                    "INSERT INTO members VALUES(?,?,?,?)",
                    (project, user, "member" if other else "owner", stamp()),
                )
            db.execute("DELETE FROM clients WHERE expires>0 AND expires<?", (time.time(),))
            db.execute(
                "INSERT INTO clients VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    uid,
                    digest(key),
                    project,
                    user,
                    client,
                    access,
                    int(private),
                    int(auto),
                    time.time() + ttl if ttl else 0,
                    stamp(),
                ),
            )
            if network:
                db.execute("INSERT INTO network_grants VALUES(?)", (uid,))
        return key

    def auth(self, key, ticket=False, *, network=False, web_label=None, device=False):
        with self.db(ticket) as db:
            c = db.execute(
                "SELECT *,EXISTS(SELECT 1 FROM network_grants WHERE client_id=clients.id) AS network FROM clients WHERE hash=?",
                (digest(key),),
            ).fetchone()
            if (
                not c
                or (c["access"] == "ticket") != ticket
                or (network and (not c["network"] or c["access"] not in ("read", "write")))
                or (web_label is not None and (c["access"] != "studio" or c["client"] != web_label))
                or (
                    web_label is None
                    and c["access"] == "studio"
                    and c["client"].startswith("Studio Web ")
                )
                or (c["expires"] and c["expires"] < time.time())
            ):
                raise PermissionError("凭证无效或已过期")
            if device or (c["access"] == "read" and not c["private"]):
                import device_registry
                root = device_registry.installed(db) and device_registry.is_root(db, c["id"])
                if root != device:
                    raise PermissionError("该密钥不适用于此接口")
            if ticket:
                db.execute("DELETE FROM clients WHERE id=?", (c["id"],))
            return dict(c)

    @staticmethod
    def permission(c, edit=False):
        if edit or c["access"] == "studio":
            return "project=? AND (owner=? OR (scope='shared' AND status='active'))", (
                c["project"],
                c["user"],
            )
        return "project=? AND status='active' AND (scope='shared' OR (owner=? AND ?=1))", (
            c["project"],
            c["user"],
            c["private"],
        )

    @staticmethod
    def public(n, c):
        out = {k: v for k, v in dict(n).items() if k not in ("idem", "origin", "project")}
        out["related"] = json.loads(out["related"])
        if n["owner"] != c["user"] or not c["private"] or c["access"] != "studio":
            out["related"] = []
        elif c["access"] == "studio":
            out["origin"] = n["origin"]
        return out

    def capabilities(self, c):
        extra = []
        if c["access"] == "write" and c["private"]:
            import pending_drafts

            with self.db() as db:
                db.execute("BEGIN")
                if pending_drafts.allowed(db, c):
                    extra.extend(("draft_search", "draft_read", "draft_status"))
        return {
            "features": [
                "context",
                "ask",
                "search",
                "read",
                "references",
                "library_search",
                "library_read",
                *extra,
                *(
                    ["private_drafts", "classify", "idempotent_writes"]
                    if c["access"] in ("studio", "write")
                    else []
                ),
            ],
            "version": 1,
            "member": c["user"],
            "project": c["project"],
            "client": c["client"],
            "access": c["access"],
            "private": bool(c["private"]),
            "auto_share": bool(c["auto"]),
            "network": bool(c.get("network", False)),
            "retrieval": ["keyword", "vector"],
            "limit": 20,
            "transports": ["http", "stdio", "streamable-http", "jsonl"],
            "manifest": "/v1/manifest",
            "events_version": 1,
            "tools": [
                "recall_capabilities",
                "recall_read",
                "recall_search",
                "recall_handoff",
                "recall_ask",
            ]
            + (["recall_propose", "recall_propose_project"] if c["access"] == "write" else []),
        }

    def read(self, c, uid):
        where, args = self.permission(c)
        with self.db() as db:
            db.execute("BEGIN")
            require_reader(db,c)
            r = db.execute("SELECT * FROM notes WHERE id=? AND " + where, (uid, *args)).fetchone()
            if not r:
                for card in self.shared_cards(db, c):
                    if card["id"] == uid:
                        return card
                raise LookupError("没有可读取的记忆")
            return self.public(r, c)

    @staticmethod
    def shared_cards(db, c):
        """Only verified derivatives, never their private IDs, titles or full source text."""
        import adaptation

        if not db.execute(
            "SELECT 1 FROM adaptation_shares WHERE project=? AND withdrawn IS NULL LIMIT 1",
            (c["project"],),
        ).fetchone():
            return
        for item in adaptation.published(db, c):
            yield dict(
                id=item["id"],
                title=item["title"],
                body=item["body"],
                owner=item["author"],
                client="署名经验",
                kind="experience",
                scope="shared",
                status="active",
                revision=1,
                related=[],
                created=item["created"],
                updated=item["created"],
            )

    def visible(self, db, c):
        where, args = self.permission(c)
        return {
            r["id"]: self.public(r, c)
            for r in db.execute(
                "SELECT * FROM notes WHERE " + where + " ORDER BY updated DESC,rowid DESC", args
            )
        }

    def index(self, db, n, *, fresh=None):
        # Ordinary writes publish a new revision. Only revision one can be a
        # new ID. Reindex passes True after a reset and False for repair, where
        # a missing vector can still have an existing FTS entry.
        if fresh is None:
            fresh = (
                n["revision"] == 1
                and db.execute("SELECT 1 FROM indexdb.vectors WHERE id=?", (n["id"],)).fetchone()
                is None
            )
        # FTS5 id is UNINDEXED. Skip its full scan on fresh inserts.
        if not fresh:
            db.execute("DELETE FROM keywords WHERE id=?", (n["id"],))
            db.execute("DELETE FROM indexdb.vectors WHERE id=?", (n["id"],))
        if n["status"] != "active":
            return
        text = n["title"] + " " + n["body"]
        db.execute("INSERT INTO keywords VALUES(?,?)", (n["id"], " ".join(sorted(terms(text)))))
        db.execute(
            "INSERT INTO indexdb.vectors VALUES(?,?,?,?)",
            (
                n["id"],
                self.encoder.key,
                n["revision"],
                self.encoder.encode(n["title"]).tobytes()
                + b"".join(
                    self.encoder.encode(part).tobytes() for part in fragments(n["title"], n["body"])
                ),
            ),
        )

    def reindex(self, force=False):
        with self.db(True) as db:
            if force:
                db.execute("DELETE FROM keywords")
                db.execute("DELETE FROM indexdb.vectors")
            # Upgrade only matching, current chunks. Older indexes and stale
            # revisions fall through to a full rebuild in this transaction.
            if not force and self.encoder.key.startswith("chunks3-"):
                prior = self.encoder.key.replace("chunks3-", "chunks2-", 1)
                pending = db.execute(
                    """SELECT n.id,n.title FROM notes n JOIN indexdb.vectors v ON n.id=v.id
                    WHERE n.status='active' AND v.model=? AND v.rev=n.revision""",
                    (prior,),
                ).fetchall()
                for uid, title in pending:
                    db.execute(
                        "UPDATE indexdb.vectors SET v=CAST(? || v AS BLOB),model=? WHERE id=?",
                        (self.encoder.encode(title).tobytes(), self.encoder.key, uid),
                    )
            for n in db.execute(
                """SELECT n.* FROM notes n LEFT JOIN indexdb.vectors v ON v.id=n.id
                WHERE n.status='active' AND (v.id IS NULL OR v.model!=? OR v.rev!=n.revision)""",
                (self.encoder.key,),
            ).fetchall():
                self.index(db, n, fresh=force)

    @staticmethod
    def conflict(db, c, title, body):
        return db.execute(
            """SELECT 1 FROM notes WHERE project=? AND (owner=? OR scope='shared')
                AND title=? AND status='active' AND body<>? LIMIT 1""",
            (c["project"], c["user"], title, body),
        ).fetchone()

    @staticmethod
    def _existing_event(db, c, idem, title, body, meta):
        if not idem:
            return None
        existing = db.execute(
            "SELECT * FROM notes WHERE project=? AND owner=? AND client=? AND idem=?",
            (c["project"], c["user"], c["client"], idem),
        ).fetchone()
        if existing:
            if existing["status"] == "archived":
                raise ValueError("事件已归档")
            if dossier.lookup(db, existing["id"], existing["revision"]) != meta:
                raise ValueError("事件的项目记录不一致")
            if (existing["title"], existing["body"]) != (title, body):
                # A partial decision changes both indexed fields. Only the
                # originating writer may replay the exact initial submission.
                if (meta or not c["private"] or c["access"] != "write" or existing["scope"] != "private"
                        or existing["status"] != "active" or not memory_events._has(db, "astra_review_log")
                        or not db.execute("""SELECT 1 FROM revisions r JOIN memory_events e
                            ON e.note=r.note AND e.revision=r.revision
                            JOIN astra_review_log j ON j.project=e.project AND j.owner=e.owner AND j.target=r.note
                            WHERE r.note=? AND r.revision=1 AND e.source='writer' AND e.client=?
                            AND e.scope='private' AND e.status='draft' AND e.action='create'
                            AND json_extract(r.record,'$.title')=? AND json_extract(r.record,'$.body')=?
                            AND j.lane='draft' AND j.state='final'
                            AND (j.outcome='partial' OR (j.outcome='accept' AND EXISTS(
                                SELECT 1 FROM astra_review_log p WHERE p.project=j.project
                                  AND p.owner=j.owner AND p.target=j.target AND p.lane=j.lane
                                  AND p.grant_hash=j.grant_hash AND p.result_revision=j.revision
                                  AND p.state='final' AND p.outcome='partial')))
                            AND j.model<>'' AND j.result_revision=?""",
                            (existing["id"], c["id"], title, body, existing["revision"])).fetchone()):
                    raise ValueError("事件已处理，内容不一致")
            if not c["private"] and existing["scope"] != "shared":
                raise PermissionError("无权访问")
        return existing

    def classify(self, c, p):
        if c["access"] not in ("write", "studio") or not c["private"]:
            raise PermissionError("需个人读写权限")
        title, body = p["title"].strip(), p["body"].strip()
        if not title or not body or secret(title + " " + body):
            raise ValueError("请填写标题和正文，去除疑似凭据")
        meta = dossier.validate(p.get("record"), c, p.get("scope", "private"), secret)
        result = decide(c, title, body, p.get("kind", "fact"), p.get("status", "active"))
        if meta:
            if c["access"] == "studio":
                result.update(
                    scope="private",
                    suggested="private",
                    rule="dossier",
                    reason="项目档案保留在个人空间。",
                )
                return result
            if p.get("id") or result["status"] == "archived":
                raise PermissionError("客户端不能修改或归档")
            with self.db() as db:
                db.execute("BEGIN")
                idem = digest(p["event_id"]) if p.get("event_id") else None
                existing = self._existing_event(db, c, idem, title, body, meta)
                return review.preview(
                    db, c, title, body, p.get("kind", "fact"), meta, p.get("status", "active"), existing
                )
        if c["access"] != "studio" and result["status"] == "active":
            with self.db() as db:
                if self.conflict(db, c, title, body):
                    result.update(
                        rule="conflict",
                        reason="已有同名异文或同项目属性值变化，转为私人草稿等待确认。",
                        scope="private",
                        suggested="private",
                        status="draft",
                    )
        return result

    def save(self, c, p, *, transaction=None):
        if c["access"] not in ("write", "studio"):
            raise PermissionError("此客户端只能读取")
        studio = c["access"] == "studio"
        if not studio and p.get("id"):
            raise PermissionError("仅作者可在管理界面修改")
        # A Studio action can commit its receipt and the note in one write transaction.
        with self.db(True) if transaction is None else nullcontext(transaction) as db:
            if c.get("id"):
                require_reader(db, c)
            old = None
            if p.get("id"):
                old = db.execute(
                    "SELECT * FROM notes WHERE id=? AND project=? AND owner=?",
                    (p["id"], c["project"], c["user"]),
                ).fetchone()
                if not old:
                    raise PermissionError("没有修改权限")
                if p.get("revision") != old["revision"]:
                    raise ValueError("已有更新，请先刷新")
                old = dict(old)
                if p.get("restore"):
                    record = db.execute(
                        "SELECT record FROM revisions WHERE note=? AND revision=?",
                        (old["id"], p["restore"]),
                    ).fetchone()
                    if not record:
                        raise ValueError("找不到该版本")
                    requested_revision = p["restore"]
                    p = json.loads(record[0])
                    p.update(
                        related=[i for i in json.loads(p["related"]) if i in self.visible(db, c)],
                        scope="private",
                        status="draft",
                    )
                    restored = dossier.lookup(db, old["id"], requested_revision)
                    if restored:
                        p["record"] = dict(restored, certainty="reported")
            meta = dossier.validate(p.get("record"), c, p.get("scope", "private"), secret)
            title = p["title"].strip()
            body = p["body"].strip()
            if not title or not body or len(title) > 100 or len(body) > 4000:
                raise ValueError("标题限 1–100 字，正文限 1–4000 字")
            if secret(title + " " + body):
                raise ValueError("疑似凭据，已拒绝写入")
            kind = p.get("kind", "fact")
            if kind not in ("fact", "preference", "decision", "experience", "event", "entity"):
                raise ValueError("未知记忆类型")
            scope = p.get("scope", "private")
            status = p.get("status", "active")
            if scope not in ("private", "shared", "auto") or status not in (
                "draft",
                "active",
                "archived",
            ):
                raise ValueError("无效状态")
            if scope == "auto":
                scope = decide(c, title, body, kind, status)["scope"]
            if not studio and not meta and status == "active" and pending_reason(title, body, kind):
                status = "draft"
            if scope == "shared" and re.search(
                r"(?i)recall-key://|\.recallkey", " ".join([title, body])
            ):
                raise PermissionError("密钥文件引用仅限私有记忆")
            if not studio and scope == "shared" and p.get("scope") != "auto":
                raise PermissionError("需由作者在管理界面确认共享")
            if not studio and status == "archived":
                raise PermissionError("无权归档")
            if status != "active":
                scope = "private"
            if not studio and not meta and status == "active" and self.conflict(db, c, title, body):
                scope, status = "private", "draft"
            if not studio and not c["private"] and scope != "shared":
                raise PermissionError("当前授权不包含个人空间")
            links = p.get("related", [])
            if type(links) != list or len(links) > 20:
                raise ValueError("关联数量超限")
            if links:
                valid = self.visible(db, c)
                if any(a not in valid or a == p.get("id") for a in links):
                    raise ValueError("关联目标不可用")
            existing = None
            idem = p.get("event_id") or None
            if idem and not old:
                idem = digest(idem)
                existing = self._existing_event(db, c, idem, title, body, meta)
                if existing and (studio or not meta):
                    return self.public(existing, c)
            if not studio and meta:
                verdict = review.preview(db, c, title, body, kind, meta, status, existing)
                if existing:
                    return dict(self.public(existing, c), review=verdict)
                status = verdict["status"]
            now = stamp()
            n = dict(
                id=old["id"] if old else new_id(),
                project=c["project"],
                owner=c["user"],
                client=old["client"] if old else c["client"],
                title=title,
                body=body,
                kind=kind,
                scope=scope,
                status=status,
                related=json.dumps(list(dict.fromkeys(links))),
                revision=old["revision"] + 1 if old else 1,
                created=old["created"] if old else now,
                updated=now,
                idem=old["idem"] if old else idem,
                origin=old["origin"]
                if old
                else digest(p["session"])[:16]
                if p.get("session")
                else "",
            )
            self._write_revision(db, c, n, meta, action="restore_version" if p.get("restore") else None)
            # Subscribe to a writer ID, never to a user-controlled label. The worker
            # receives references only. Old records, retries and Studio edits never enter.
            if (
                not studio
                and not old
                and scope == "private"
                and c.get("id")
                and automation_policy.mode(db, (n["project"], n["owner"])) == "legacy"
                and db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_plans'"
                ).fetchone()
            ):
                db.execute(
                    """INSERT OR IGNORE INTO agent_inbox(plan,note,revision)
                       SELECT id,?,1 FROM agent_plans WHERE project=? AND owner=? AND client=?
                       AND (kind<>'projects' OR ?)""",
                    (n["id"], n["project"], n["owner"], c["id"], bool(meta)),
                )
            result = self.public(n, c)
            if not studio and meta:
                result["review"] = verdict
            return result

    def _write_revision(self, db, c, n, meta, *, action=None):
        db.execute("INSERT OR REPLACE INTO notes VALUES (" + ",".join(":" + k for k in n) + ")", n)
        db.execute(
            "INSERT INTO revisions VALUES(?,?,?,?)",
            (n["id"], n["revision"], json.dumps(n, ensure_ascii=False), c["client"]),
        )
        if meta:
            db.execute(
                "INSERT INTO project_records(note,revision,payload) VALUES(?,?,?)",
                (n["id"], n["revision"], json.dumps(meta, ensure_ascii=False)),
            )
        self.index(db, n)
        memory_events.emit(db, c, n, action=action)

    def context(self, c, query, limit=4, *, branch='', receipt=None):
        if not safe_turn(query) or len(query.strip()) < 2 or query.strip().lower() in {
            "ok",
            "好的",
            "收到",
            "继续",
            "可以",
            "嗯嗯",
            "你好",
            "谢谢",
            "明白",
        }:
            return {"text": "", "items": []}
        from automatic import render_context

        return render_context(self.search(c, query, limit, automatic=True, branch=branch, receipt=receipt))

    def search(self, c, query, limit=5, automatic=False, *, branch="", receipt=None):
        query = query.strip()
        if not query or len(query) > 2000 or secret(query):
            raise ValueError("查询为空、过长或含敏感信息")
        if not 1 <= limit <= 20:
            raise ValueError("最多召回 20 条")
        started = time.perf_counter_ns()
        task = receipt.get("task") if automatic and receipt else None
        # Only the original query vector can be reused, in this one request.
        # Authorization, visible revisions and evidence are checked anew on each pass.
        if task and task.embedding and task.embedding[0] == self.encoder.key and query == task.query:
            q = task.embedding[1]
        else:
            q = self.encoder.encode(query)
        probes = []
        if task and receipt["state"] == "expanded":
            try:
                probes = [(phrase, self.encoder.encode(phrase)) for phrase in receipt["phrases"]]
            except Exception:
                probes = []
                receipt["state"] = "error"
        trace = dict(automatic=automatic, limit=limit,
                     encode_us=(time.perf_counter_ns() - started) // 1000)
        where, args = self.permission(c)
        # SQLite busy retries can starve another search. Queue locally before
        # BEGIN IMMEDIATE so the ACL snapshot and audit remain atomic.
        with self.search_gate, self.db(True) as db, local_scan() if automatic else nullcontext():
            from ranking import bind_reader

            bind_reader(db, c, self.features, self.vectors, self.checked_context)
            if task:
                if not task.current(db, self._catalog_queue):
                    probes, receipt["state"] = [], "stale"
                elif probes and time.monotonic() > task.deadline:
                    probes, receipt["state"] = [], "timeout"
            hits = []
            allowed = (where + " AND status='active'", args)
            from ask_routes import requested_window
            import evolution

            window = requested_window(query)
            if window:
                allowed = window.scope(allowed)

            hidden = [uid for uid, weight in evolution.hints(db, c).items() if weight <= 0]
            if hidden:
                allowed = (
                    allowed[0] + " AND n.id NOT IN (SELECT value FROM json_each(?))",
                    (*allowed[1], json.dumps(hidden)),
                )
            gate = None
            if automatic:
                from automatic import ContextGate

                base_scope = allowed
                gate = ContextGate(db, query, trace, checked=self.checked_context)
                allowed = gate.plan(allowed, c, self.encoder, branch=branch)
            elif branch:
                from automatic import branch_scope

                allowed = branch_scope(allowed, branch, db=db)
            directory = None
            if not automatic and query.startswith(("知识分类/", "项目档案/", "项目关联/", "事实演化/")):
                from astra_knowledge import Directory

                directory = Directory(db, c, getattr(self, "_catalog_queue", None), query, branch)
                allowed = directory.restrict(allowed)
            call_id = task.call if task else new_id()
            optimization = None
            if task:
                if receipt["state"] != "stale":
                    optimization = task.optimization
            elif automatic and receipt:
                import retrieval_feedback
                import retrieval_paths

                # Claim the signed turn exactly once *before* selecting a policy.
                # The claim, final call and trace share this write transaction.
                signed = receipt.get("signed")
                if retrieval_feedback.record(db, c, signed, query, branch, limit, call_id):
                    receipt["call"] = call_id
                    optimization = retrieval_paths.current(
                        db, getattr(self, "_catalog_queue", None), c, call_id, query, branch,
                        int(signed.split(".", 2)[1]) / 1000)
            weight = 1.
            if automatic and c["private"]:
                from adaptation import automatic_weight

                weight = optimization["weight"] if optimization else automatic_weight(db, c)
                trace["semantic_weight"] = weight
            ranked = rank(
                db, allowed, query, q, limit, self.encoder.key, self.features, self.vectors,
                trace=trace, admit=directory or gate, probes=probes, semantic_weight=weight,
            )
            if optimization:
                import retrieval_paths

                # Compare in the same snapshot and with independent admission budgets.
                # A new local ordering cannot create a new right to transmit a question.
                if not task and weight != 1. and retrieval_paths.needs_flash(
                        query, trace, [{"similarity": round(r[2], 3)} for r in ranked]):
                    standard = dict(automatic=True, limit=limit, encode_us=trace["encode_us"], semantic_weight=1.)
                    check = ContextGate(db, query, standard, checked=self.checked_context)
                    scope = check.plan(base_scope, c, self.encoder, branch=branch)
                    prior = rank(db, scope, query, q, limit, self.encoder.key, self.features, self.vectors,
                                 trace=standard, admit=check)
                    if not retrieval_paths.needs_flash(
                            query, standard, [{"similarity": round(r[2], 3)} for r in prior]):
                        gate, ranked, trace = check, prior, standard
                trace["optimization"] = optimization
            filtering = time.perf_counter_ns()
            for _, i, sim, lex, chunk in ranked:
                row = gate.rows[i] if gate else db.execute("SELECT * FROM notes WHERE id=?", (i,)).fetchone()
                note = self.public(row, c)
                note.update(similarity=round(sim, 3), keyword=lex)
                if gate:
                    note["excerpt"] = gate.excerpts[i]
                    gate.decorate(note)
                hits.append(note)
            trace["filtered"] = trace["ranked"] - len(hits)
            shared = 0
            # Match explicitly shared, short action cards by text. They have no private vector.
            # Published cards do not carry a verified revision timestamp.
            if directory is None and not automatic and not branch and not window and c["access"] != "studio":
                query_terms = terms(query)
                for card in self.shared_cards(db, c):
                    common = query_terms & terms(card["title"] + " " + card["body"])
                    if common and (query_terms == common or len(common) >= 2):
                        shared += 1
                        card.update(similarity=None, keyword=True)
                        hits.insert(0 if query_terms == common else len(hits), card)
                hits = hits[:limit]
            done = time.perf_counter_ns()
            trace.update(
                shared=shared, returned=len(hits),
                filter_us=(done - filtering) // 1000 + trace.pop("screen_us", 0), total_us=(done - started) // 1000,
            )
            # Store hit references only. Never log raw prompts or tokens.
            audit = [{k: n[k] for k in ("id", "revision", "keyword", "similarity")} for n in hits]
            if automatic:
                trace["weak_match"] = bool(len(hits) == 1 and hits[0]["similarity"] < .55)
            if task and receipt.get("preflight") and optimization:
                optimization["ms"] = int((time.monotonic() - receipt["preflight"]) * 1000)
                optimization["error"] = receipt["state"] in ("timeout", "error")
                if probes and retrieval_paths.sufficient(trace, hits, query=query):
                    optimization["saved"] = True
                elif receipt["state"] != "timeout":
                    # The insufficient probe is discarded, including its candidates.
                    # Flash will start again from the original question and local results.
                    receipt["retry"] = True
                    return []
            if gate and c["access"] in ("read", "write") and c.get("id"):
                import context_preview

                trace["preview"] = context_preview.capture(call_id, c, hits, gate)
            if task and not receipt.get("local"):
                # One request, one final audit. Preserve the original timestamp and read order.
                original = set(task.before)
                served = {(n["id"], n["revision"]) for n in hits}
                trace["lookup"] = dict(provider=task.provider, reason=task.reason, state=receipt["state"],
                                       before=len(original), added=len(served - original) if probes else 0,
                                       probes=len(probes),
                                       ms=int((time.monotonic() - receipt["start"]) * 1000))
                if probes and task.directions:
                    trace["lookup"]["directions"] = task.directions
            if task:
                if db.execute("""UPDATE calls SET hits=? WHERE id=? AND project=? AND user=? AND client=?""",
                              (json.dumps(audit), call_id, c["project"], c["user"], c["client"])).rowcount:
                    db.execute("UPDATE retrieval_traces SET statistics=? WHERE call_id=?",
                               (json.dumps(trace), call_id))
                return hits
            db.execute(
                "INSERT INTO calls VALUES(?,?,?,?,?,?,?)",
                (
                    call_id,
                    c["project"],
                    c["user"],
                    c["client"],
                    stamp(),
                    call_id[:10] if automatic else digest(query)[:10],
                    json.dumps(audit),
                ),
            )
            db.execute(
                "INSERT INTO retrieval_traces VALUES(?,?)", (call_id, json.dumps(trace))
            )
            if automatic and receipt and receipt.get("call") == call_id:
                receipt["trace"] = trace
                if optimization:
                    receipt["embedding"] = self.encoder.key, q
            return hits

    def version(self, db, c):
        # Scope the change signal to exactly what the current member may see.
        if c["access"] != "studio":
            raise PermissionError("仅限管理界面")
        where, args = self.permission(c)
        notes = tuple(
            db.execute(
                "SELECT count(*),max(rowid),sum(revision) FROM notes WHERE " + where, args
            ).fetchone()
        )
        identity = (c["project"], c["user"])
        import draft_review
        if c["private"] and draft_review.available(db):
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='astra_delegation'").fetchone():
                notes += (db.execute("SELECT enabled_at FROM astra_delegation WHERE project=? AND owner=?", identity).fetchone() is not None,)
            notes += tuple(db.execute("SELECT count(*),max(changed) FROM draft_checks WHERE project=? AND owner=?", identity).fetchone())
        last = db.execute(
            "SELECT id FROM calls WHERE project=? AND user=? ORDER BY at DESC,rowid DESC LIMIT 1",
            identity,
        ).fetchone()
        clients = db.execute(
            "SELECT id FROM clients WHERE project=? AND user=? AND access IN ('read','write') ORDER BY id",
            identity,
        )
        where, args = library.eligibility(c, True)
        docs = tuple(
            db.execute("SELECT count(*),max(rowid) FROM sources WHERE " + where, args).fetchone()
        )
        return digest(
            json.dumps((notes, docs, last[0] if last else None, [r[0] for r in clients]))
        )[:24]

    def state(self, c):
        if c["access"] != "studio":
            raise PermissionError("仅限管理界面")
        with self.db() as db:
            db.execute("BEGIN")
            import draft_review
            import astra_decisions
            notes = self.visible(db, c)
            for row in dossier.rows(db, c, False):
                notes[row["id"]]["record"] = json.loads(row["payload"])
            calls = []
            visibility = None
            for row in db.execute(
                """SELECT c.*,t.statistics FROM calls c
                   LEFT JOIN retrieval_traces t ON t.call_id=c.id
                   WHERE c.project=? AND c.user=? ORDER BY c.at DESC,c.rowid DESC LIMIT 200""",
                (c["project"], c["user"]),
            ):
                r = dict(row)
                stats = json.loads(r.pop("statistics") or "{}")
                preview = stats.pop("preview", None)
                if stats and c["private"]:
                    if "lookup" in stats:
                        record = db.execute("""SELECT status,input_tokens,output_tokens,total_tokens,elapsed_ms
                            FROM agent_ledger WHERE project=? AND owner=? AND job=? AND provider=?""",
                            (c["project"], c["user"], r["id"], stats["lookup"]["provider"])).fetchone()
                        stats["lookup"]["usage"] = dict(record) if record else None
                    r["trace"] = stats
                hits = json.loads(r["hits"])
                if preview is not None:
                    # Do not copy offsets, fingerprints or grant IDs into the
                    # Studio state. Check the original reader on this snapshot.
                    if c["private"] and visibility is None:
                        from context_preview import Visibility

                        visibility = Visibility(db, c)
                    client = visibility.original(r["client"], preview) if visibility else None
                    if not client:
                        hits = []
                        r["preview"] = "unavailable"
                    else:
                        r["preview"] = "recorded"
                r["hits"] = [
                    a
                    for a in hits
                    if a["id"] in notes
                    and notes[a["id"]]["revision"] == a["revision"]
                    and notes[a["id"]]["status"] == "active"
                    and (preview is None or visibility.allowed(client, notes[a["id"]]))
                ]
                calls.append(r)
            import device_registry
            managed = set()
            if device_registry.installed(db):
                managed = {r[0] for r in db.execute(
                    "SELECT id FROM device_keys WHERE project=? AND owner=? UNION ALL "
                    "SELECT client FROM device_clients JOIN device_keys ON device=id WHERE project=? AND owner=?",
                    (c["project"], c["user"]) * 2)}
            clients = [
                dict(r)
                for r in db.execute(
                    "SELECT id,client,access,private,auto,created,EXISTS(SELECT 1 FROM network_grants WHERE client_id=clients.id) AS network FROM clients WHERE user=? AND project=? AND access IN ('read','write') ORDER BY created DESC",
                    (c["user"], c["project"]),
                )
                if r["id"] not in managed
            ]
            if c["private"]:
                device_registry.with_hosts(db, (c["project"], c["user"]), clients)
            pref = db.execute(
                "SELECT value FROM prefs WHERE user=? AND project=?", (c["user"], c["project"])
            ).fetchone()
            return dict(
                version=self.version(db, c),
                project=c["project"],
                user=c["user"],
                notes=list(notes.values()),
                draft_reviews=draft_review.view(db,c,notes),
                decisions=astra_decisions.history(db,c,notes),
                library=library.counts(db, c),
                calls=calls,
                clients=clients,
                prefs=json.loads(pref[0]) if pref else {},
                model=self.encoder.name,
                dimensions=self.encoder.dims,
            )
