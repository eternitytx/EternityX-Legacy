"""Strict, private Studio image commands and an independent text-only client endpoint."""

from contextlib import asynccontextmanager
from typing import Annotated, Literal
from fastapi import Body, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool

import image_agent
import image_features as features
import image_library as library


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Search(Strict):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=20)


class List(Strict):
    op: Literal["list"]
    offset: int = Field(default=0, ge=0, le=1000000)
    limit: int = Field(default=24, ge=1, le=48)


class Find(Strict):
    op: Literal["search"]
    image: str = Field(default="", max_length=900000)
    query: str = Field(default="", max_length=2000)
    limit: int = Field(default=24, ge=1, le=48)


class Upload(Strict):
    op: Literal["upload"]
    image: str = Field(min_length=1, max_length=900000)
    title: str = Field(default="", max_length=100)


class Target(Strict):
    id: str = Field(pattern="^[0-9a-f]{32}$")
    version: int | None = Field(default=None, ge=1, le=2**63 - 1)


class Action(Target):
    op: Literal["get", "delete"]


class Analyze(Target):
    op: Literal["analyze", "retry"]
    consent: StrictBool


class Question(Target):
    op: Literal["question"]
    question: str = Field(min_length=1, max_length=400)
    consent: StrictBool
    version: int = Field(ge=1, le=2**63 - 1)


class Similar(Target):
    op: Literal["similar"]
    limit: int = Field(default=24, ge=1, le=48)


class Edit(Target):
    op: Literal["edit"]
    caption: str = Field(min_length=1, max_length=500)


class Access(Target):
    op: Literal["access"]
    enabled: StrictBool


Command = Annotated[
    List | Find | Upload | Action | Analyze | Similar | Edit | Access | Question,
    Body(discriminator="op"),
]


def handle(worker, actor, p):
    store = worker.store
    with store.db() as db:
        area = library.scope(store, db, actor)
    if p.op in ("list", "search", "similar"):
        if p.op == "list":
            with store.db() as db:
                db.execute("BEGIN")
                area = library.scope(store, db, actor)
                result = library.browse(db, area, p.offset, p.limit)
        elif p.op == "similar":
            result = library.search(store, actor, "", p.limit, similar_id=p.id)
        else:
            visual = (
                features.extract(features.file_bytes(p.image), similar=True)["feature"]
                if p.image
                else None
            )
            result = library.search(store, actor, p.query, p.limit, feature=visual)
        model = worker.model(actor)
        return dict(
            result,
            review=area.review,
            engine=dict(
                ready=features.available(),
                provider="Flash",
                model=model.model if model else "",
                vlm=bool(model),
                local=False,
                ocr=False,
            ),
        )
    if p.op == "get":
        with store.db() as db:
            db.execute("BEGIN")
            return library.one(db, library.scope(store, db, actor), p.id, full=True)
    if p.op == "question":
        if not p.consent:
            raise PermissionError("发送图片和问题需要本次确认。")
        return worker.question(actor, area, p.id, p.version, p.question)
    if p.op == "edit":
        if area.review:
            raise PermissionError("待核图片不能修改归属人的说明。")
        return library.edit(store, actor, p.id, p.version, p.caption)
    if p.op == "upload":
        if area.review:
            raise PermissionError("待核图片仅供核对。")
        raw = features.file_bytes(p.image)
        prepared = library.prepare(store, raw, p.title)
        with store.db(True) as db:
            return library.insert(db, library.scope(store, db, actor), prepared)
    with store.db(True) as db:
        area = library.scope(store, db, actor)
        if area.review and p.op == "access":
            raise PermissionError("待核图片不能修改私人客户端授权。")
        if p.op in ("analyze", "retry"):
            if not p.consent:
                raise PermissionError("本次发送图片需要确认。")
            return worker.submit(db, actor, area, p.id, p.version)
        return library.change(db, area, p.op, p.id, p.version, getattr(p, "enabled", None))


def mount(app, queue, actor, admin):
    worker = image_agent.Worker(queue)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(server):
        async with original(server) as state, worker.running():
            yield state

    app.router.lifespan_context = lifespan

    @app.post("/v1/studio/images")
    def gallery(p: Command, c=Depends(admin)):
        return handle(worker, c, p)

    @app.post("/v1/images/search")
    def image_search(p: Search, c=Depends(actor)):
        return library.client_search(queue.store, c, p.query, p.limit)
