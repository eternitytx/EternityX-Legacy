"""Interactive lookup, using the existing model worker and the ordinary authorization/ledger path."""

from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass, field
import logging
import queue as tasks
import threading
import time

import agent_ledger
import agent_models
import agent_policy
from file_guard import local_scan
import lookup_plan
import lookup_policy
import retrieval_paths

LOG = logging.getLogger(__name__)


@dataclass
class Request:
    actor: dict
    call: str
    grant: tuple
    query: str
    branch: str
    sent: float
    provider: str
    reason: str
    before: tuple
    deadline: float
    optimization: dict | None = None
    embedding: tuple = field(default=(), repr=False)
    claimed: Future = field(default_factory=Future)
    ready: threading.Event = field(default_factory=threading.Event)
    state: str = "waiting"
    phrases: tuple = ()
    directions: str = ""

    def current(self, db, queue):
        key = db, queue, self.actor, self.call, self.query, self.branch, self.sent
        if queue.stop.is_set() or not self.grant or lookup_policy.permit(*key) != self.grant:
            return False
        if not self.optimization:
            return True
        active = retrieval_paths.current(*key)
        return bool(active and all(active[k] == self.optimization[k] for k in ("id", "weight", "flash")))

    def run(self, queue):
        who = self.actor["project"], self.actor["user"]
        if time.monotonic() >= self.deadline - .15:
            self.state = "busy"
            return
        with queue.store.db(True) as db, local_scan():
            if not self.current(db, queue) or not lookup_plan.safe(self.query):
                self.state = "stale"
                return
            import model_roles,agent_tools
            try:
                model = model_roles.selected(db,who,queue,self.provider)
            except agent_tools.Obsolete:
                self.state = "stale"
                return
            payload = lookup_plan.message(self.provider, self.query)
            if time.monotonic() >= self.deadline - .15:
                self.state = "busy"
                return
            agent_policy.admit(db, who, self.call, self.provider, model.model, payload,destination=model)
        # The network never owns the SQLite writer or an application-level search lock.
        start = time.monotonic()
        actual, usage, diagnostic, phrases = None, {}, None, ()
        status = "error"
        try:
            reply = agent_models.role_complete(self.provider, model, payload)
            usage, actual = reply.usage, reply.actual
            if actual not in agent_models.versions(model.model):
                raise ValueError("model mismatch")
            with local_scan():
                if self.provider == "astra":
                    phrases, self.directions = lookup_plan.evidence_plan(reply.item, self.query)
                else:
                    phrases = lookup_plan.parse(reply.item, self.query)
            status = "ok"
        except agent_models.CallError as exc:
            usage, actual, diagnostic = exc.usage, exc.actual, exc.code
        except ValueError:
            status, diagnostic = "invalid", "invalid"
        except Exception as exc:
            diagnostic = "model"
            LOG.warning("Interactive planning unavailable (%s)", type(exc).__name__)
        elapsed = int((time.monotonic() - start) * 1000)
        # Always settle a dispatched call, including a late response or a revoked session.
        with queue.store.db(True) as db:
            agent_policy.finish(db, who, self.call, self.provider, status, usage, elapsed, actual, diagnostic)
        if time.monotonic() >= self.deadline:
            self.state = "timeout"
        elif status == "ok":
            self.state = "expanded" if phrases else "no_plan"
            self.phrases = phrases
        else:
            self.state = "error"


def service_one(queue):
    """Jobs are ephemeral and never retried. Only this process holds the question."""
    try:
        task = queue.interactive.get_nowait()
    except tasks.Empty:
        return False
    try:
        # Cancellation and worker ownership are mutually exclusive. A caller
        # which already returned local results cannot create a delayed charge.
        if not task.claimed.set_running_or_notify_cancel():
            return True
        task.claimed.set_result(True)
        task.run(queue)
    except agent_ledger.BudgetExceeded:
        task.state = "budget"
    except Exception as exc:
        task.state = "error"
        LOG.warning("Interactive lookup deferred (%s)", type(exc).__name__)
    finally:
        task.ready.set()
        queue.interactive.task_done()
    return True


def _local(queue, task, limit, local):
    """A cancelled route has no model receipt. Recheck after any intervening policy change."""
    if not task or not task.optimization:
        return local
    try:
        return queue.store.context(task.actor, task.query, limit, branch=task.branch,
                                   receipt=dict(task=task, local=True, state="local"))
    except Exception:
        return dict(text="", items=[])


def _preflight(queue, task, limit):
    policy = task.optimization
    if (not policy or task.provider != "flash" or policy["flash"] == "standard"
            or time.monotonic() >= task.deadline - .15):
        return None
    began = time.monotonic()
    try:
        with local_scan():
            phrases = retrieval_paths.preflight(task.query, policy["flash"])
        if not phrases:
            return None
        policy["preflight"] = True
        info = dict(task=task, local=True, preflight=began, state="expanded", phrases=phrases)
        result = queue.store.context(task.actor, task.query, limit, branch=task.branch, receipt=info)
        if not info.get("retry"):
            return result
    except Exception as exc:
        policy.update(preflight=True, error=True, saved=False, ms=int((time.monotonic() - began) * 1000))
        LOG.warning("Local probe unavailable (%s)", type(exc).__name__)
    return None


def refine(queue, actor, query, branch, limit, local, receipt, start):
    """A proven signed read is necessary, not sufficient. No read grant comes from a header."""
    if not receipt or not receipt.get("call"):
        return local
    query = query.strip()
    task = None
    try:
        with local_scan():
            selection = lookup_plan.route(query, receipt["trace"], local["items"])
        if not selection:
            return local
        sent = int(receipt["signed"].split(".", 2)[1]) / 1000
        with queue.store.db() as db:
            db.execute("BEGIN")
            grant = lookup_policy.permit(db, queue, actor, receipt["call"], query, branch, sent)
        provider, reason = selection
        # Current Codex submit commands have six seconds. Hermes grants its
        # external provider eight seconds. Use the paired channel, never a hint
        # supplied by an arbitrary client, and leave room for the local read.
        window = (6.65 if grant and grant[-1] == "hermes" else 5.1) if provider == "astra" else 2.25
        task = Request(actor, receipt["call"], grant, query, branch, sent, provider, reason,
                       tuple((x["id"], x["revision"]) for x in local["items"]), start + window,
                       optimization=receipt["trace"].get("optimization"), embedding=receipt.get("embedding", ()))
        if not grant:
            return _local(queue, task, limit, local)
        result = _preflight(queue, task, limit)
        if result is not None:
            return result
        if not queue.workers or time.monotonic() >= task.deadline - .15:
            return _local(queue, task, limit, local)
        try:
            queue.interactive.put_nowait(task)
            queue.wake[True].set()
        except tasks.Full:
            return _local(queue, task, limit, local)
    except Exception as exc:
        LOG.warning("Local context retained (%s)", type(exc).__name__)
        return _local(queue, task, limit, local)
    # When a daily task already owns the shared model worker, give it only a
    # short handoff window. Do not spend the entire cloud budget in the queue.
    busy = False
    try:
        task.claimed.result(timeout=min(.35, max(0, task.deadline - time.monotonic())))
    except TimeoutError:
        busy = task.claimed.cancel()
    done = not busy and task.ready.wait(max(0, task.deadline - time.monotonic()))
    # A new snapshot is mandatory even on timeout: a source may have changed during the wait.
    try:
        info = dict(task=task, state=task.state if done else "busy" if busy else "timeout",
                    phrases=task.phrases if done else (), start=start)
        return queue.store.context(actor, query, limit, branch=branch, receipt=info)
    except Exception as exc:
        LOG.warning("Could not revalidate context (%s)", type(exc).__name__)
        return dict(text="", items=[])
