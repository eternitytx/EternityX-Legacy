"""One-time, per-picture cloud consent. Jobs are not replayable after process exit."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
from queue import Queue, Empty, Full
from threading import BoundedSemaphore, Event, Thread
import time

from fastapi import HTTPException

import agent_ledger as ledger
import agent_models as models
import agent_policy as policy
import image_features as features
import image_library as library
from memory import new_id, stamp

INTERRUPTED = "识别已中断，请重新确认。"
MESSAGES = {
    "timeout": "云端超时，送达与用量待确认。不会自动重试。",
    "invalid": "云端返回格式异常，原有描述已保留。",
    "mismatch": "实际返回的模型与授权模型不符。",
    "unavailable": "当前模型授权不可用。",
    "model": "云端识别失败，请稍后重试。",
    "rate": "触发服务商限流，请稍后重试。",
    "auth": "服务商拒绝了本次授权。",
    "budget": "当前调用或用量预算不足。",
    "interrupted": INTERRUPTED,
    "protected": "识别结果可能包含敏感信息，未保存该结果。",
}


@dataclass(frozen=True)
class Task:
    job: str
    uid: str
    actor: dict
    area: library.Scope

    @property
    def who(self):
        return self.actor["project"], self.actor["user"]


def reserve(db, task, model, kind="index"):
    limits = policy.read(db, task.who)
    # Conservative ceiling for one 896px preview and a bounded structured response.
    size = 8192
    if not limits.unlimited and limits.task_tokens < size:
        raise ledger.BudgetExceeded
    ledger.reserve(db, task.who, task.job, "flash", model.model, size, limits.model_dump())
    db.execute(
        "INSERT INTO agent_dispatch(job,provider,started) VALUES(?,?,?)",
        (task.job, "flash", stamp()),
    )
    db.execute("INSERT INTO picture_calls VALUES(?,?)", (task.job, kind))


def receipt_status(diagnostic):
    if not diagnostic:
        return "ok"
    if diagnostic == "interrupted":
        return "interrupted"
    if diagnostic in {"protected", "mismatch", "invalid"}:
        return "invalid"
    return "error"


def can_send(row):
    if row["protected"] or library.guarded(
        row["title"], row["caption"], row["ocr"], json.loads(row["labels"])
    ):
        raise PermissionError("这张图片已标记为受保护，不能发送。")


def answer_text(item):
    if (
        not isinstance(item, dict)
        or set(item) != {"answer", "sensitive"}
        or type(item["sensitive"]) is not bool
        or not isinstance(item["answer"], str)
    ):
        raise models.CallError("invalid")
    if item["sensitive"]:
        raise models.CallError("protected")
    if not item["answer"].strip() or len(item["answer"]) > 1200:
        raise models.CallError("invalid")
    try:
        answer = features.clean(item["answer"], 1200)
    except ValueError:
        raise models.CallError("protected") from None
    if library.guarded("", answer, "", []):
        raise models.CallError("protected")
    return answer


def checked(store, row, item):
    if not isinstance(item, dict) or set(item) != {"caption", "ocr", "labels"}:
        raise models.CallError("invalid")
    tags = item["labels"]
    if not isinstance(tags, list) or len(tags) > 20 or not all(isinstance(t, str) for t in tags):
        raise models.CallError("invalid")
    if (
        not isinstance(item["caption"], str)
        or not item["caption"].strip()
        or not isinstance(item["ocr"], str)
    ):
        raise models.CallError("invalid")
    try:
        caption = features.clean(item["caption"], 500)
        ocr = features.clean(item["ocr"], 4000)
        labels = list(
            dict.fromkeys(
                json.loads(row["colors"]) + [features.clean(t, 80) for t in tags if t.strip()]
            )
        )[:24]
    except ValueError:
        raise models.CallError("protected") from None
    if "受保护" in labels or "疑似敏感图片" in caption:
        raise models.CallError("protected")
    protected = library.guarded(row["title"], caption, ocr, labels)
    encoded, key = features.embed(store, row["title"], caption, labels, ocr)
    return (caption, ocr, json.dumps(labels, ensure_ascii=False), int(protected), encoded, key)


class Worker:
    def __init__(self, agents):
        self.agents = agents
        self.store = agents.store
        self.tasks = Queue(maxsize=24)
        self.stop = Event()
        self.interactive = BoundedSemaphore(1)

    def model(self, actor):
        return self.agents.providers_for((actor["project"], actor["user"])).get("flash")

    def question(self, actor, area, uid, version, question):
        """One synchronous, explicit visual question. No history or answer stored."""
        text = features.clean(question, 400)
        if not text or library.guarded("", text, "", []):
            raise ValueError("请检查问题，避免包含个人信息或敏感文字。")
        if not self.interactive.acquire(blocking=False):
            raise HTTPException(429, "有图片正在问答，请稍后重试。")
        try:
            task = Task(new_id(), uid, actor, area)
            return self._question(task, version, text)
        finally:
            self.interactive.release()

    def _question(self, task, version, text):
        def check(db):
            area = library.scope(self.store, db, task.actor)
            if area != task.area or self.stop.is_set():
                raise PermissionError("授权已失效。")
            row = library.fetch(db, area, task.uid, version, fields=library.CARD + ",preview")
            can_send(row)
            if row["job"]:
                raise HTTPException(409, "请等本次识别完成。")
            return row

        with self.store.db(True) as db:
            row = check(db)
            model = self.model(task.actor)
            if not model:
                raise PermissionError("尚未配置本人的 Flash 图片问答。")
            try:
                reserve(db, task, model, "question")
            except ledger.BudgetExceeded:
                raise HTTPException(429, MESSAGES["budget"]) from None
        started = time.monotonic()
        usage, actual, diagnostic, answer = {}, None, None, ""
        try:
            reply = models.question_image(model, row["preview"], text)
            usage, actual = reply.usage, reply.actual
            answer = answer_text(reply.item)
        except models.CallError as exc:
            diagnostic = exc.code
            usage, actual = exc.usage or usage, exc.actual or actual
        except Exception:
            diagnostic = "invalid"
        with self.store.db(True) as db:
            try:
                check(db)
            except (HTTPException, PermissionError, ValueError, OSError):
                diagnostic = "interrupted"
            policy.finish(
                db,
                task.who,
                task.job,
                "flash",
                receipt_status(diagnostic),
                usage,
                int((time.monotonic() - started) * 1000),
                actual,
                diagnostic,
            )
            if diagnostic == "protected":
                db.execute(
                    "UPDATE pictures SET protected=1,enabled=0,version=version+1 WHERE id=?",
                    (task.uid,),
                )
        if diagnostic == "interrupted":
            raise HTTPException(409, "图片或授权已变化，已丢弃回答。")
        return dict(
            id=task.uid,
            model=actual,
            usage=usage or None,
            answer=answer if not diagnostic else "",
            diagnostic=MESSAGES.get(diagnostic, MESSAGES["model"]) if diagnostic else "",
            protected=diagnostic == "protected",
        )

    @asynccontextmanager
    async def running(self):
        with self.store.db(True) as db:
            db.execute(
                "UPDATE pictures SET job=NULL,enabled=0,diagnostic=?,version=version+1 WHERE job IS NOT NULL",
                (INTERRUPTED,),
            )
        self.stop.clear()
        thread = Thread(target=self.loop, name="recall-picture", daemon=True)
        thread.start()
        try:
            yield
        finally:
            self.stop.set()
            await asyncio.to_thread(thread.join, 1.0)

    def submit(self, db, actor, area, uid, version):
        if not self.model(actor):
            raise PermissionError("尚未配置本人的 Flash 图片识别。")
        row = library.fetch(db, area, uid, version)
        if row["job"]:
            raise HTTPException(409, "此图片正在处理中。")
        can_send(row)
        if self.stop.is_set():
            raise HTTPException(503, "任务服务暂不可用。")
        job = new_id()
        db.execute(
            "UPDATE pictures SET enabled=0,job=?,diagnostic='',usage=NULL,version=version+1 WHERE id=?",
            (job, uid),
        )
        # Only keep the authenticated identity, never the bearer hash or image bytes.
        minimal = {
            k: actor.get(k) for k in ("user", "project", "access", "private", "id", "network")
        }
        try:
            self.tasks.put_nowait(Task(job, uid, minimal, area))
        except Full:
            raise HTTPException(429, "识别队列已满，请稍后再试。") from None
        return library.one(db, area, uid)

    def loop(self):
        while not self.stop.is_set():
            try:
                task = self.tasks.get(timeout=0.3)
            except Empty:
                continue
            try:
                self.process(task)
            except Exception:
                # Never print vendor errors, payloads, transcripts or image data.
                try:
                    with self.store.db(True) as db:
                        db.execute(
                            "UPDATE pictures SET job=NULL,diagnostic=?,version=version+1 WHERE id=? AND job=?",
                            (INTERRUPTED, task.uid, task.job),
                        )
                        db.execute(
                            "UPDATE agent_ledger SET status='interrupted' WHERE job=? AND status='running'",
                            (task.job,),
                        )
                except Exception:
                    pass
            finally:
                self.tasks.task_done()

    def authorized(self, db, task):
        if self.stop.is_set() or library.scope(self.store, db, task.actor) != task.area:
            raise PermissionError
        row = library.fetch(db, task.area, task.uid, fields=library.CARD + ",colors,preview")
        can_send(row)
        if row["job"] != task.job:
            raise PermissionError
        return row

    def process(self, task):
        started = time.monotonic()
        values = None
        diagnostic = None
        usage = {}
        actual = None
        reserved = False
        try:
            with self.store.db(True) as db:
                row = self.authorized(db, task)
                model = self.model(task.actor)
                if not model:
                    raise PermissionError
                reserve(db, task, model)
            reserved = True
            reply = models.describe_image(model, row["preview"])
            usage, actual = reply.usage, reply.actual
            values = checked(self.store, row, reply.item)
        except ledger.BudgetExceeded:
            diagnostic = "budget"
        except models.CallError as exc:
            diagnostic = exc.code
            usage, actual = exc.usage or usage, exc.actual or actual
        except (PermissionError, HTTPException):
            diagnostic = "interrupted"
        except Exception:
            diagnostic = "invalid"
        with self.store.db(True) as db:
            try:
                self.authorized(db, task)
            except (HTTPException, PermissionError, OSError, ValueError):
                diagnostic = "interrupted"
            if reserved:
                status = receipt_status(diagnostic)
                policy.finish(
                    db,
                    task.who,
                    task.job,
                    "flash",
                    status,
                    usage,
                    int((time.monotonic() - started) * 1000),
                    actual,
                    diagnostic,
                )
            tail = (json.dumps(usage) if usage else None, task.uid, task.job)
            if diagnostic:
                db.execute(
                    """UPDATE pictures SET job=NULL,version=version+1,diagnostic=?,
                        protected=max(protected,?),usage=? WHERE id=? AND job=?""",
                    (
                        MESSAGES.get(diagnostic, MESSAGES["model"]),
                        int(diagnostic == "protected"),
                        *tail,
                    ),
                )
            else:
                db.execute(
                    """UPDATE pictures SET caption=?,ocr=?,labels=?,protected=?,embedding=?,encoder=?,
                       origin='cloud',job=NULL,diagnostic='',version=version+1,model=?,usage=? WHERE id=? AND job=?""",
                    (*values, actual, *tail),
                )
