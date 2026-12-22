"""One device per key. Only Studio can mint a key, only the bootstrap can use it."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fastapi import Body, Depends, HTTPException, Request, Response
from pydantic import Field

import agent_queue
from device_pairing import Pairing
import device_registry as devices
import http_api
import learn_store as records
from device_guide import guide, instructions


class ListDevices(records.Strict):
    op: Literal["list"]


class Create(records.Strict):
    op: Literal["create"]
    label: str = Field(default="", max_length=60)


class PairStart(records.Strict):
    op: Literal["pair_start"]
    label: str = Field(default="", max_length=60)


class PairControl(records.Strict):
    op: Literal["pair_status", "pair_approve", "pair_cancel"]
    pair: records.ID
    pin: str = Field(default="", pattern=r"^[0-9]{6}$")


class Existing(records.Strict):
    op: Literal["rotate", "revoke"]
    id: records.ID


Label = Annotated[str, Field(max_length=60)]


class Connect(records.Strict):
    installation: records.ID
    channel: Literal["codex", "hermes", "mcp"]
    program: Label
    profile: Label = ""
    computer: Label = ""
    system: Label = ""
    hardware: Label = ""
    version: Label = ""
    agent: Label = ""


# Never package a directory tree, local credentials or installation state.
KIT = (
    "device_setup.py", "mac/codex_setup.py", "mac/remote_mcp.py", "adapters/__init__.py",
    "adapters/device_mcp.py", "adapters/codex_hook.py",
    *("adapters/recall/" + name for name in (
        "__init__.py", "activity.py", "ask.py", "checkout.py", "client.py", "delivery.py",
        "drafts.py", "draft_context.py", "evidence.py", "images.py", "learning.py", "project.py", "provider.py",
        "turn_consent.py", "plugin.yaml",
    )),
)


def package():
    directory = Path(__file__).resolve().parent
    buf = BytesIO()
    with ZipFile(buf, "w") as archive:
        for name in KIT:
            path = directory / name
            if not path.is_file() or path.resolve() != path:
                raise HTTPException(503, "客户端安装包不可用")
            archive.writestr(ZipInfo(name), path.read_bytes(), compress_type=ZIP_DEFLATED)
    return buf.getvalue()


def mount(app, store, admin, network, port):
    with store.db() as db:
        db.executescript(devices.SCHEMA)
    pairs = app.state.device_pairing = Pairing()
    base = network.web.origin if network and network.web else f"http://127.0.0.1:{port}"

    @app.api_route("/connect.md", methods=["GET", "HEAD"], include_in_schema=False)
    def connection_guide():
        return Response(instructions(base), media_type="text/markdown",
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @app.post("/v1/studio/devices")
    def manage(p: Annotated[ListDevices | Create | Existing | PairStart | PairControl, Body(discriminator="op")],
               c=Depends(admin)):
        if not c["private"] or c["client"] == "Studio Picture Review":
            raise PermissionError("仅限本人私人空间")
        who = records.identity(c)
        write = p.op not in ("list", "pair_start", "pair_status")
        with store.db(write) as db:
            if not write:
                db.execute("BEGIN")
            if not agent_queue.authorized(db, who, c["id"]):
                raise PermissionError("请重新登录当前空间")
            if isinstance(p, PairStart):
                return pairs.start(who, c["id"], p.label, base, sha256(package()).hexdigest())
            if isinstance(p, PairControl):
                return pairs.manage(who, c["id"], p.op, p.pair, p.pin)
            issued = {}
            if p.op == "create":
                issued = devices.create(db, who, p.label)
            elif p.op == "rotate":
                issued = devices.rotate(db, who, p.id)
            elif p.op == "revoke":
                devices.revoke(db, who, p.id)
            if issued:
                issued.update(guide(base, issued["token"]))
            return dict(devices=devices.listing(db, who), **issued)

    def bootstrap(request: Request):
        token = http_api.api_secret(request.headers)
        if token and not request.url.query:
            try:
                return store.auth(token, network=True, device=True), token
            except PermissionError:
                pass
        raise HTTPException(401, "需要有效的设备密钥")

    @app.post("/v1/device/connect")
    def connect(p: Connect, auth=Depends(bootstrap)):
        actor, token = auth
        with store.db(True) as db:
            return devices.connect(db, actor, token, p.model_dump())

    @app.post("/v1/device/pair", include_in_schema=False)
    def pair(request: Request, payload: dict):
        key = http_api.api_secret(request.headers)
        if key and not request.url.query:
            if key.startswith("rka_once_"):
                return pairs.claim(key, payload)
            if key.startswith("rka_wait_") and not payload:
                return pairs.redeem(store, key)
        raise HTTPException(401, "需要有效的配对请求")

    @app.get("/v1/device-kit.zip")
    def kit(request: Request):
        key = http_api.api_secret(request.headers)
        if key and key.startswith("rka_once_") and not request.url.query:
            pairs.check(key, download=True)
        else:
            bootstrap(request)
        return Response(package(), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="device-kit.zip"'})
