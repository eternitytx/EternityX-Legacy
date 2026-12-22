"""Durable, owner-scoped work for the memory curator. No network or inference in a writer."""

import runtime_config
from contextlib import asynccontextmanager
import asyncio
import json
import logging
import queue as tasks
from pathlib import Path
import sqlite3
import threading
import time

import automation_existing
import automation_policy
import retrieval_feedback
import lookup_policy
import lookup_review
import astra_decisions
import astra_register
import astra_hierarchy
import retrieval_policy
import retrieval_optimizer
import automatic_lookup
import filing
import auto_catalog
import catalog_worker
import curator
import astra_daily
import astra_knowledge
import semantic_loop
import semantic_store
import astra_full
import brain_loop
import horizon_loop
import history_index
import agent_ledger as ledger
import agent_links as links
import agent_models as models
import agent_plans as plans
import agent_policy as policy
import agent_routing as routing
import agent_tools as tools
import keeper_state
import session_context
import learn_store
import learn_worker
import project_discovery
import project_briefs
import managed_learning
import memory_events
from memory import new_id, stamp
from sharing import decide

LOG = logging.getLogger("recall.agent")
PENDING = ("queued", "checking", "thinking", "verifying")
SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_watch(
    project TEXT NOT NULL, owner TEXT NOT NULL, enabled_at TEXT NOT NULL,
    PRIMARY KEY(project, owner)
);
CREATE TABLE IF NOT EXISTS agent_jobs(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL,
    mode TEXT NOT NULL, goal TEXT NOT NULL, refs TEXT NOT NULL,
    session TEXT, binding TEXT, requested TEXT, state TEXT NOT NULL,
    created TEXT NOT NULL, updated TEXT NOT NULL, result TEXT, error TEXT,
    UNIQUE(project,owner,requested)
);
CREATE INDEX IF NOT EXISTS agent_history ON agent_jobs(project,owner,created DESC);
CREATE INDEX IF NOT EXISTS agent_pending ON agent_jobs(state,mode,created);
CREATE TABLE IF NOT EXISTS agent_changes(
    job TEXT NOT NULL, slot INTEGER NOT NULL, action TEXT NOT NULL,
    note TEXT NOT NULL, revision INTEGER NOT NULL, applied TEXT NOT NULL,
    undone INTEGER, reverted TEXT, PRIMARY KEY(job,slot)
);
DROP TRIGGER IF EXISTS agent_new_draft;
CREATE TRIGGER agent_new_draft AFTER INSERT ON notes
WHEN NEW.revision=1 AND NEW.scope='private' AND NEW.status='draft'
 AND NEW.client<>'Recall Agent'
 AND NOT EXISTS (SELECT 1 FROM automation_modes WHERE project=NEW.project AND owner=NEW.owner AND mode='paused')
 AND NOT EXISTS (SELECT 1 FROM automation_holds WHERE project=NEW.project AND owner=NEW.owner AND suspended=1)
 AND EXISTS (SELECT 1 FROM agent_watch WHERE project=NEW.project AND owner=NEW.owner)
BEGIN
    INSERT INTO agent_jobs(id,project,owner,mode,goal,refs,state,created,updated)
    VALUES(lower(hex(randomblob(16))),NEW.project,NEW.owner,'watch','organize',
           json_array(json_array(NEW.id,NEW.revision)),'queued',NEW.created,NEW.created);
END;
CREATE TRIGGER IF NOT EXISTS agent_revoke AFTER DELETE ON members
BEGIN
    DELETE FROM agent_watch WHERE project=OLD.project AND owner=OLD.user;
    DELETE FROM agent_changes WHERE job IN
        (SELECT id FROM agent_jobs WHERE project=OLD.project AND owner=OLD.user);
    DELETE FROM agent_jobs WHERE project=OLD.project AND owner=OLD.user;
END;
"""


def member(db, identity):
    return bool(db.execute("SELECT 1 FROM members WHERE project=? AND user=?", identity).fetchone())


def authorized(db, identity, session):
    return bool(
        db.execute(
            """SELECT 1 FROM clients WHERE project=? AND user=? AND id=?
           AND access='studio' AND private=1 AND (expires=0 OR expires>?)""",
            (*identity, session, time.time()),
        ).fetchone()
    ) and member(db, identity)


def watching(db, identity):
    return bool(
        db.execute("SELECT 1 FROM agent_watch WHERE project=? AND owner=?", identity).fetchone()
    )


def snapshot(db, identity, refs):
    rows = tools.load(db, identity, refs)
    if len({tools.group(n["record"]) for n in rows}) > 1:
        raise ValueError("请分开选择不同主题、分支的档案与普通记忆。")
    return rows


def submit(db, actor, request, queue):
    identity = (actor["project"], actor["user"])
    refs = [[r.id, r.revision] for r in request.notes]
    if len({uid for uid, _ in refs}) != len(refs):
        raise ValueError("请勿重复选择同一条记忆。")
    rows = snapshot(db, identity, refs)
    if request.mode in models.PATHS:
        policy.ensure_allowed(db, identity, rows)
        preview = models.preview(
            rows, request.goal, request.mode, queue.providers_for(identity), request.question
        )
        if request.op == "preview":
            return preview
        if not request.consent or request.fingerprint != preview["fingerprint"]:
            raise PermissionError("请重新预览并授权本次发送。")
    elif request.op == "preview" or request.question or request.goal == "question":
        raise ValueError("本地提问请使用问记忆检索。")
    elif request.consent or request.fingerprint:
        raise ValueError("本地任务不使用发送授权。")
    prior = db.execute(
        "SELECT * FROM agent_jobs WHERE project=? AND owner=? AND requested=?",
        (*identity, request.request_id),
    ).fetchone()
    if prior:
        if (json.loads(prior["refs"]), prior["goal"], prior["mode"], prior["binding"]) != (
            refs,
            request.goal,
            request.mode,
            request.fingerprint,
        ):
            raise ValueError("同一请求编号的内容已经改变。")
        return {"id": prior["id"]}
    if (
        db.execute(
            """SELECT count(*) FROM agent_jobs WHERE project=? AND owner=? AND mode<>'watch'
           AND state IN ('queued','checking','thinking','verifying')""",
            identity,
        ).fetchone()[0]
        >= 8
    ):
        raise ValueError("已有 8 个任务在处理，请稍后再试。")
    job, now = new_id(), stamp()
    db.execute(
        """INSERT INTO agent_jobs(id,project,owner,mode,goal,refs,session,binding,requested,state,created,updated)
           VALUES(?,?,?,?,?,?,?,?,?,'queued',?,?)""",
        (
            job,
            *identity,
            request.mode,
            request.goal,
            json.dumps(refs),
            actor["id"],
            request.fingerprint,
            request.request_id,
            now,
            now,
        ),
    )
    if request.question:
        queue.questions[job] = request.question
    return {"id": job}


class Queue:
    def __init__(self, store, assistant, *, providers=None):
        self.store = store
        self.questions = {}
        self.interactive = tasks.Queue(maxsize=2)
        self.owner = None
        self.legacy = None
        self.config_error = False
        self.review_models = {}
        if providers is None:
            try:
                providers, self.owner = models.runtime(store)
            except Exception:
                LOG.warning("Recall Agent provider configuration unavailable")
                providers, self.config_error = {}, True
            if (
                not self.config_error
                and not self.owner
                and assistant
                and assistant.model == tools.ASTRA
            ):
                self.legacy = assistant
                providers = {"astra": assistant}
        if self.owner:
            import agent_config
            try:
                self.review_models = agent_config.load(reviews=True)
            except PermissionError:
                LOG.warning("Recall SOTA profiles unavailable")
        self.providers = dict(providers)
        self.stop = threading.Event()
        self.wake = {False: threading.Event(), True: threading.Event()}
        self.workers = []
        self.archive = None
        self._archive_lock = threading.Lock()
        with self.store.db() as db:
            db.executescript(
                SCHEMA
                + ledger.SCHEMA
                + policy.SCHEMA
                + plans.SCHEMA
                + links.SCHEMA
                + keeper_state.SCHEMA
                + session_context.SCHEMA
                + learn_store.SCHEMA
                + automation_policy.LEARNING_SCHEMA
                + retrieval_feedback.SCHEMA
                + lookup_policy.SCHEMA
                + lookup_review.SCHEMA
                + memory_events.LEARNING_SCHEMA
                + filing.LEARNING_SCHEMA
                + automation_existing.SCHEMA
                + managed_learning.SCHEMA
                + catalog_worker.SCHEMA
                + auto_catalog.SCHEMA
                + curator.storage.SCHEMA
                + curator.SCHEMA
                + brain_loop.brain_store.SCHEMA
                + horizon_loop.horizon_store.SCHEMA
                + history_index.SCHEMA
                + astra_full.SCHEMA
                + astra_daily.SCHEMA
                + astra_register.SCHEMA
                + semantic_store.SCHEMA
                + retrieval_policy.SCHEMA
            )

    def mount_archive(self):
        # A restore, portable test or alternate database must never publish to
        # the real account's directory. The path cannot be supplied over HTTP.
        home = runtime_config.root()
        if self.store.root == home / "data" and self.store.root.resolve() == self.store.root:
            from managed_archive import ManagedArchive
            from local_keys import identity

            # Other private space owners may use the same central service.
            # Their readable files must never be written under this login.
            try:
                self.archive = ManagedArchive(self.store, home / "archives", operator=lambda: identity(home)[0])
            except (OSError, sqlite3.Error, ValueError):
                self.archive = None
                LOG.warning("Recall local archive unavailable")

    def maintain_archive(self, *, force=False):
        if self.archive is None:
            return
        import managed_archive

        with self._archive_lock:
            if not force:
                with self.store.db() as db:
                    if not managed_archive.pending(db):
                        return
            self.archive.tick(force=force)

    def providers_for(self, identity):
        return self.providers if self.owner is None or self.owner == identity[1] else {}

    def status(self, db, identity):
        pending = db.execute(
            """SELECT COUNT(*) FROM agent_jobs WHERE project=? AND owner=?
               AND state IN ('queued','checking','thinking','verifying')""",
            identity,
        ).fetchone()[0]
        return dict(
            running=len(self.workers) == 2
            and all(t.is_alive() for t in self.workers)
            and not self.stop.is_set(),
            pending=pending,
        )

    def claim(self, cloud):
        with self.store.db() as db:
            row = db.execute(
                """SELECT * FROM agent_jobs j WHERE state='queued' AND (mode IN ('flash','astra','progressive'))=?
                   AND ((j.mode<>'watch' AND j.session<>'') OR NOT EXISTS
                        (SELECT 1 FROM automation_holds h WHERE h.project=j.project AND h.owner=j.owner AND h.suspended=1))
                   ORDER BY created,rowid LIMIT 1""",
                (cloud,),
            ).fetchone()
        if row and self.transition(row["id"], "checking", previous="queued"):
            return dict(row)
        return None

    def transition(self, job, state, *, previous=None, result=None, error=None):
        with self.store.db(True) as db:
            return (
                db.execute(
                    """UPDATE agent_jobs SET state=?,updated=?,result=?,error=?
                   WHERE id=? AND state IN ('queued','checking','thinking','verifying')
                   AND (state<>'queued' OR (mode<>'watch' AND session<>'') OR NOT EXISTS
                        (SELECT 1 FROM automation_holds h WHERE h.project=agent_jobs.project
                         AND h.owner=agent_jobs.owner AND h.suspended=1))
                   AND (? IS NULL OR state=?)""",
                    (
                        state,
                        stamp(),
                        json.dumps(result, ensure_ascii=False) if result else None,
                        error,
                        job,
                        previous,
                        previous,
                    ),
                ).rowcount
                == 1
            )

    def active(self, db, job):
        if self.stop.is_set():
            return False
        identity = (job["project"], job["owner"])
        row = db.execute("SELECT state FROM agent_jobs WHERE id=?", (job["id"],)).fetchone()
        if not row or row["state"] not in PENDING or not member(db, identity):
            return False
        if job["mode"] == "watch":
            return (automation_policy.allows(db, identity, "maintain")
                    and watching(db, identity))
        if not job["session"]:
            return (automation_policy.mode(db, identity) == "legacy"
                    and plans.current(db, identity, job, self.providers_for(identity)))
        if job["mode"] in models.PATHS:
            if db.execute(
                "SELECT 1 FROM keeper_requests WHERE job=? AND client=?",
                (job["id"], job["session"]),
            ).fetchone():
                return keeper_state.permitted(
                    db, identity, self.providers_for(identity), job["session"]
                )
            return authorized(db, identity, job["session"])
        return True

    def check_job(self, db, job, refs):
        if not self.active(db, job):
            raise tools.Obsolete
        identity = job["project"], job["owner"]
        notes = snapshot(db, identity, refs)
        if job["goal"] == "question":
            import evolution

            weights = evolution.hints(
                db, dict(project=identity[0], user=identity[1], private=1, access="studio")
            )
            if any(weights.get(n["id"], 1) <= 0 for n in notes):
                raise tools.Obsolete
        if job["mode"] in models.PATHS:
            try:
                policy.ensure_allowed(db, identity, notes)
            except PermissionError:
                raise tools.Obsolete from None
        return notes

    def dispatch(self, job, refs, provider, local):
        """Re-authorize, reserve, release SQLite, send once, settle even on cancellation."""
        uid, identity = job["id"], (job["project"], job["owner"])
        providers = self.providers_for(identity)
        with self.store.db(True) as db:
            notes = self.check_job(db, job, refs)
            try:
                message = models.preview(
                    notes, job["goal"], job["mode"], providers, self.questions.get(uid, "")
                )
            except ValueError:
                raise tools.Obsolete from None
            if message["fingerprint"] != job["binding"]:
                raise tools.Obsolete
            model = providers[provider]
            policy.admit(db, identity, uid, provider, model.model, message)
            db.execute(
                "UPDATE agent_jobs SET state='thinking',updated=? WHERE id=?", (stamp(), uid)
            )
        started = time.monotonic()
        status, usage, actual, diagnostic = "error", {}, None, None
        try:
            if model is self.legacy:
                try:
                    raw, usage = model.complete(message["system"], message["text"], agent=True)
                    actual = model.model
                except ValueError:
                    raise models.CallError() from None
            else:
                reply = models.complete(provider, model, message)
                raw, usage, actual = reply.item, reply.usage, reply.actual
            if not self.transition(uid, "verifying"):
                status = "interrupted"
                raise tools.Obsolete
            with self.store.db() as db:
                db.execute("BEGIN")
                notes = self.check_job(db, job, refs)
            try:
                proposals = tools.parse_result(raw, notes, job["goal"])
            except ValueError:
                raise models.CallError("invalid", usage=usage, actual=actual) from None
            safe, reasons = routing.review(notes, local, job["goal"], proposals)
            status = "ok"
            return safe, reasons, usage
        except models.CallError as exc:
            diagnostic, usage, actual = exc.code, exc.usage, exc.actual
            status = "invalid" if exc.code in ("mismatch", "invalid") else "error"
            raise
        except tools.Obsolete:
            status = "interrupted"
            raise
        finally:
            elapsed = int((time.monotonic() - started) * 1000)
            with self.store.db(True) as db:
                policy.finish(
                    db, identity, uid, provider, status, usage, elapsed, actual, diagnostic
                )

    def execute(self, job):
        """Local tools always run first. A second call is possible only with two explicit grants."""
        identity = (job["project"], job["owner"])
        uid, mode, goal = job["id"], job["mode"], job["goal"]
        refs = json.loads(job["refs"])

        def alive():
            with self.store.db() as db:
                return self.active(db, job)

        try:
            with self.store.db() as db:
                db.execute("BEGIN")
                notes = self.check_job(db, job, refs)
            local = tools.check(self.store, identity, notes, [], alive)
            reasons, outcome, usage = [], "local", {}
            if mode == "progressive" and goal != "question":
                reasons = routing.preflight(notes, local, goal)
            suggestions = []
            if mode not in models.PATHS or reasons:
                if not reasons:
                    suggestions = tools.extract(notes, goal)
            else:
                for provider in models.PATHS[mode]:
                    try:
                        proposals, issues, counts = self.dispatch(job, refs, provider, local)
                    except (ledger.BudgetExceeded, models.CallError) as exc:
                        code = "budget" if isinstance(exc, ledger.BudgetExceeded) else exc.code
                        reasons.append(code)
                        if mode != "progressive":
                            self.transition(
                                uid,
                                "failed",
                                error=code,
                                result={
                                    "usage": getattr(exc, "usage", {}),
                                    "route": {"outcome": "review", "reasons": reasons},
                                },
                            )
                            return
                        # A transport, quota, identity or model error is never a reason
                        # to switch vendors. Only an authenticated reply may be re-evaluated.
                        if (
                            provider == "flash"
                            and code == "invalid"
                            and getattr(exc, "actual", None)
                        ):
                            continue
                        outcome = "review"
                        break
                    for key, n in counts.items():
                        usage[key] = usage.get(key, 0) + n
                    suggestions = proposals
                    reasons.extend(issues)
                    outcome = "review" if issues else provider
                    if not issues:
                        break
            if goal == "question":
                local["answers"] = suggestions
                local["findings"] = []
            else:
                tools.add_proposals(self.store, identity, notes, suggestions, local)
                for f in local["findings"]:
                    if f["op"] == "draft":
                        p = f["proposal"]
                        tip = decide(
                            {"access": "studio"}, p["title"], p["body"], p["kind"], "active"
                        )
                        f["sharing"] = dict(suggested=tip["suggested"], reason=tip["reason"])
            local.update(
                usage=usage, route=dict(reasons=list(dict.fromkeys(reasons)), outcome=outcome)
            )
            with self.store.db(True) as db:
                self.check_job(db, job, refs)
                for item in local["findings"]:
                    if item.get("target"):
                        (target,) = tools.load(db, identity, [item["target"]])
                        if target["status"] != "active":
                            raise tools.Obsolete
                db.execute(
                    "UPDATE agent_jobs SET state='ready',updated=?,result=? WHERE id=?",
                    (stamp(), json.dumps(local, ensure_ascii=False), uid),
                )
        except tools.Obsolete:
            self.transition(uid, "stale")
        except Exception as exc:
            LOG.warning("Curator task stopped (%s)", type(exc).__name__)
            self.transition(uid, "failed", error="local")
        finally:
            self.questions.pop(uid, None)

    def loop(self, cloud):
        last_tick = float("-inf")
        last_archive, last_local = time.monotonic(), float("-inf")
        while not self.stop.is_set():
            self.wake[cloud].clear()
            job = None
            if not cloud and time.monotonic() - last_local >= 1:
                last_local = time.monotonic()
                try:
                    force = last_local - last_archive >= 30
                    self.maintain_archive(force=force)
                    if force:
                        last_archive = last_local
                except Exception as exc:
                    LOG.warning("Archive maintenance deferred (%s)", type(exc).__name__)
                try:
                    filing.tick(self.store)
                except Exception as exc:
                    LOG.warning("Private filing deferred (%s)", type(exc).__name__)
            try:
                if cloud and automatic_lookup.service_one(self):
                    continue
                if not cloud and time.monotonic() - last_tick > 15:
                    last_tick = time.monotonic()
                    if plans.tick(self.store, self.providers_for):
                        self.wake[True].set()
                    keeper_state.tick(self.store)
                    project_discovery.tick(self.store)
                    retrieval_feedback.prune(self.store)
                    retrieval_optimizer.monitor(self)
                processed = learn_worker.batch(self, cloud)
                job = self.claim(cloud)
                if job:
                    self.execute(job)
                if cloud and not job and not processed and time.monotonic() - last_tick > 12:
                    last_tick = time.monotonic()
                    project_briefs.batch(self)
                if job or processed:
                    continue
                # Ordinary reads, turn capture, explicit tasks and project briefs
                # have priority over replay/backfill on the same two workers.
                maintained = managed_learning.batch(self, cloud)
                # One projection batch after primary work, then yield to turn
                # capture and retrieval even during a long initial backfill.
                if not cloud and not self.stop.is_set() and catalog_worker.tick(self.store):
                    self.wake[False].wait(.2)
                    continue
                if not cloud and not maintained and curator.tick(self):
                    self.wake[False].wait(.05)
                    continue
                if cloud and not maintained and not self.stop.is_set():
                    import draft_review
                    maintained = (draft_review.tick(self) or astra_decisions.tick(self) or lookup_review.tick(self)
                                  or astra_register.tick(self) or astra_hierarchy.tick(self)
                                  or astra_decisions.suggestions(self)
                                  or retrieval_optimizer.tick(self)
                                  or brain_loop.batch(self) or astra_full.batch(self) or horizon_loop.batch(self)
                                  or semantic_loop.batch(self))
                if not cloud and not maintained and not self.stop.is_set():
                    maintained = astra_daily.tick(self) or astra_knowledge.tick(self) or horizon_loop.scan(self)
                if maintained:
                    self.stop.wait(.08 if not cloud else .25)
                    continue
            except sqlite3.Error as exc:
                LOG.warning("Curator database busy (%s)", type(exc).__name__)
            except Exception as exc:
                LOG.warning("Agent scheduling deferred (%s)", type(exc).__name__)
            self.wake[cloud].wait(2 if not cloud else 15)

    @asynccontextmanager
    async def running(self):
        # One Recall service per data directory. A restart never replays cloud consent.
        self.stop.clear()
        with self.store.db(True) as db:
            ledger.recover(db)
            astra_register.recover(db)
            import review_journal
            review_journal.recover(db)
            db.execute("UPDATE draft_checks SET state='failed' WHERE state='running'")
            retrieval_optimizer.recover(db)
            learn_worker.recover(db)
            memory_events.recover(db)
            managed_learning.recover(db)
            db.execute("UPDATE astra_full_jobs SET state='failed',reason='interrupted' WHERE state='running'")
            brain_loop.recover(db)
            horizon_loop.recover(db)
            semantic_store.recover(db)
            db.execute("UPDATE project_briefs SET state='interrupted' WHERE state='running'")
            db.execute(
                """UPDATE agent_jobs SET state=CASE WHEN mode IN ('astra','flash','progressive')
                   THEN 'cancelled' ELSE 'queued' END,
                   updated=? WHERE state IN ('queued','checking','thinking','verifying')""",
                (stamp(),),
            )
        await asyncio.to_thread(self.maintain_archive, force=True)
        workers = [
            threading.Thread(
                target=self.loop,
                args=(cloud,),
                name="recall-" + ("model" if cloud else "local"),
                daemon=True,
            )
            for cloud in (False, True)
        ]
        for t in workers:
            t.start()
        self.workers = workers
        try:
            yield
        finally:
            self.stop.set()
            for event in self.wake.values():
                event.set()
            for t in workers:
                await asyncio.to_thread(t.join, 1)
            self._curator_job = None
            self._astra_build = None
            self._astra_indexes = {}
            self._astra_check = 0
            self.questions.clear()
            self.workers = []
