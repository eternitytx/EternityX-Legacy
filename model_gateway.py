"""Private Studio connections. Only opaque, immutable route IDs leave the vault."""
import runtime_config
import contextlib
import fcntl
import hmac
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

import agent_config
import agent_models as models
from assist import Assistant
from vault import Vault, canonical, read_private

OPENAI = "https://api.openai.com/v1"
PATHS = {"flash": "/chat/completions", "astra": "/responses"}
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,127}")


class Problem(Exception):
    pass


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["list","test","save","remove","login","poll","logout","cancel"]
    base: str = Field(default="", max_length=500)
    key: SecretStr = Field(default=SecretStr(""), repr=False, max_length=4096)
    wire: Literal["flash","astra"] = "astra"
    model: str = Field(default="",max_length=128)
    receipt: str = Field(default="",max_length=160)
    slot: str = Field(default="",max_length=80)
    account: str = Field(default="",max_length=80)
    companion: bool = False
    attempt: str = Field(default="",max_length=80)


def eligible(queue, who):
    return (getattr(queue,"owner",None)==who[1] and
            queue.store.root.absolute()==runtime_config.root()/"data")


@contextlib.contextmanager
def registry(who, write=False):
    # Single encrypted file per space. Atomic replacement also covers token rotation.
    v = Vault()
    aad = b"Recall/gateway/v1\0"+canonical(who)
    path = v.directory / ("gateway-"+v.tag(aad)[:32]+".bin")
    guard = (v.private/(path.stem+".lock")).open("a+b") if write else contextlib.nullcontext()
    with guard as lock:
        if write:
            fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            data = read_private(path)
            state = json.loads(v._aead.decrypt(data[:12],data[12:],aad))
        else:
            state = {"routes":{}, "accounts":{}, "host":uuid.uuid4().urn}
        yield state
        if write:
            nonce = secrets.token_bytes(12)
            data = nonce + v._aead.encrypt(nonce, canonical(state), aad)
            if len(data)>32768:
                raise Problem("连接存储已满，请移除不用的连接。")
            agent_config._replace(path,data)


@dataclass(frozen=True)
class Connection(Assistant):
    who: tuple
    wire: str
    account: str

    def describe(self):
        return dict(**super().describe(), channel="ChatGPT" if self.account else
                    "Responses" if self.wire=="astra" else "Chat", ref=self.key_path[-6:])


def connection(who, slot, r):
    return Connection(r["base"]+PATHS[r["wire"]],r["model"],slot,who,r["wire"],r["account"])


def catalog(queue,who):
    if not eligible(queue,who):
        return {}
    try:
        with registry(who) as s:
            return {k:connection(who,k,r) for k,r in s["routes"].items()
                    if not r["account"] or s["accounts"][r["account"]].get("refresh")}
    except Exception:
        return {}  # Existing bindings fail closed.


def summary(queue,who):
    if not eligible(queue,who):
        return None
    try:
        with registry(who) as s:
            return dict(accounts=[dict(id=k,active=bool(a.get("refresh"))) for k,a in s["accounts"].items()],
                        routes=[dict(slot=k,account=r["account"],**connection(who,k,r).describe())
                                for k,r in s["routes"].items()])
    except Exception:
        return {"error":True}


def normalize(raw):
    parts = urlsplit(raw.strip().rstrip("/"))
    if (parts.scheme!="https" or not re.fullmatch(r"[A-Za-z0-9.-]+(?::[0-9]{1,5})?",parts.netloc)
            or (not parts.port and ":" in parts.netloc) or parts.query or parts.fragment
            or not re.fullmatch(r"(?:/[a-zA-Z0-9_.~-]+)*",parts.path)
            or any(x in (".","..") for x in parts.path.split("/"))):
        raise Problem("请输入 HTTPS API 地址，不含用户名、密钥、查询参数或片段。")
    path = parts.path.removesuffix("/chat/completions").removesuffix("/responses")
    return "https://"+parts.netloc.lower()+(path or "/v1")


def public_socket(addr, timeout, *args, **kwargs):
    # Resolve once. Connect to the checked sockaddr, retaining TLS hostname/SNI.
    infos = socket.getaddrinfo(*addr,type=socket.SOCK_STREAM)
    for _,_,_,_,sa in infos:
        ip = ipaddress.ip_address(sa[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or
                ip.version==6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or
                                   ip in ipaddress.ip_network("64:ff9b::/96"))):
            raise Problem("仅允许公网 HTTPS 模型接口。")
    for fam,typ,proto,_,sa in infos[:3]:
        sock = socket.socket(fam,typ,proto)
        try:
            sock.settimeout(timeout)
            sock.connect(sa)
            return sock
        except OSError:
            sock.close()
    raise Problem("无法连接模型服务，请检查 API 地址。")


def request(url,key,body=None,timeout=18,stream=False):
    p = urlsplit(url)
    conn = http.client.HTTPSConnection(p.hostname,p.port,timeout=timeout,context=ssl.create_default_context())
    conn._create_connection = public_socket
    try:
        headers = {"Authorization":"Bearer "+key, "Content-Type":"application/json","Accept-Encoding":"identity"}
        conn.request("POST" if body else "GET",p.path,canonical(body) if body else None,headers)
        with conn.getresponse() as res:
            if res.status!=200:
                raise models.CallError({401:"auth",403:"auth",429:"rate"}.get(res.status,"model"),transport=res.status)
            limit = 4194304 if stream else models.MAX_REPLY if body else 1048576
            data = res.read(limit+1)
            if len(data)>limit or res.getheader("Content-Encoding","identity")!="identity":
                raise Problem("模型响应过大或编码不受支持。")
            if stream:
                from chatgpt_login import completed
                return completed(data)
            return data
    finally:
        conn.close()


def valid_id(name,key):
    from agent_ledger import blocked
    return (isinstance(name,str) and MODEL.fullmatch(name) and "://" not in name
            and key not in name and not blocked(name))


def listing(base,key,oauth):
    data = json.loads(request(base+"/models",key))
    rows = data.get("models" if oauth else "data")
    if not isinstance(rows,list):
        raise Problem("未识别模型列表，请核对接口格式。")
    result = {}
    for row in rows:
        if not isinstance(row,dict) or oauth and row.get("visibility")!="list":
            continue
        name = row.get("slug" if oauth else "id")
        if valid_id(name,key):
            label = row.get("display_name") if oauth else None
            result[name] = label[:100] if isinstance(label,str) and key not in label else name
    return [{"id":k,"label":v} for k,v in list(result.items())[:1000]]


def invoke(route,key,body,timeout):
    wire, model = route["wire"],route["model"]
    stream = bool(route["account"])
    if stream:
        body = dict(body,stream=True,store=False)
        body.pop("max_output_tokens",None)
        body.pop("tools",None)
    raw = request(route["base"]+PATHS[wire],key,body,timeout,stream)
    return models.decode(wire,raw,key,expected_model=model)


def send(model,body,timeout):
    import chatgpt_login
    try:
        with registry(model.who) as s:
            r = s["routes"][model.key_path]
            if model != connection(model.who,model.key_path,r):
                raise PermissionError
        key = chatgpt_login.token(model.who,r["account"]) if r["account"] else r["key"]
        return invoke(r,key,body,timeout)
    except models.CallError:
        raise
    except Exception:
        raise models.CallError("unavailable") from None


def stamp(who,uid,r,expiry):
    return str(expiry)+"."+Vault().tag(b"gateway/test/"+canonical([who,uid,r,expiry]))


def check(queue,actor):
    import agent_queue
    who = (actor["project"],actor["user"])
    if (not actor["private"] or actor["access"]!="studio" or actor["client"]=="Studio Picture Review"
            or not eligible(queue,who)):
        raise PermissionError
    with queue.store.db(False) as db:
        if not agent_queue.authorized(db,who,actor["id"]):
            raise PermissionError
    return who


def manage(queue,actor,c):
    import chatgpt_login as login
    who = check(queue,actor)
    uid = actor["id"]
    if c.op in ("login","poll","cancel","logout"):
        return login.manage(who,uid,c,lambda:check(queue,actor))
    if c.op=="remove":
        with queue.store.db(True) as db:
            for table in ("managed_model_choices","sota_review_choice"):
                if db.execute(f"SELECT 1 FROM {table} WHERE project=? AND owner=? AND slot=?",(*who,c.slot)).fetchone():
                    raise Problem("请先将使用此连接的角色切换到其他模型。")
            with registry(who,True) as s:
                s["routes"].pop(c.slot,None)
        return {"ok":True}
    if c.account:
        if c.base or c.key.get_secret_value():
            raise Problem("ChatGPT 账号不能使用自定义地址或密钥。")
        base, wire, key = OPENAI,"astra",login.token(who,c.account)
    else:
        base, wire, key = normalize(c.base),c.wire,c.key.get_secret_value().strip()
        if not re.fullmatch(r"[!-~]{1,4096}",key) or key in base:
            raise Problem("请单独填写有效的 API Key。")
    if c.op=="list":
        choices = listing(base,key,bool(c.account))
        check(queue,actor)
        return {"models":choices}
    if not valid_id(c.model,key):
        raise Problem("请输入有效的模型 ID。")
    route = dict(base=base,wire=wire,account=c.account,model=c.model,key="" if c.account else key)
    if c.op=="test":
        if c.account and not any(m["id"]==c.model for m in listing(base,key,True)):
            raise Problem("当前账号未提供此模型。")
        body = models.role_payload("flash",connection(who,"probe",route),
                                   {"system":"只返回 JSON 对象。","text":'Return exactly {"ok":true}.'})[1]
        body["messages" if wire=="flash" else "input"][-1]["content"]='Return exactly {"ok":true} as JSON.'
        body["max_tokens" if wire=="flash" else "max_output_tokens"]=128
        rep = invoke(route,key,body,25)
        if rep.item.get("ok") is not True:
            raise Problem("已连接，但模型未通过 JSON 输出测试。")
        check(queue,actor)
        return {"receipt":stamp(who,uid,route,int(time.time())+300),"model":rep.actual}
    expiry = int(c.receipt.split(".")[0] or 0)
    if expiry<time.time() or not hmac.compare_digest(c.receipt,stamp(who,uid,route,expiry)):
        raise Problem("配置已变化或测试已过期，请重新测试。")
    check(queue,actor)
    with registry(who,True) as s:
        routes = s["routes"]
        if c.account and not s["accounts"][c.account].get("refresh"):
            raise Problem("请重新登录 ChatGPT。")
        for slot,existing in routes.items():
            if route==existing:
                return {"slot":slot,"duplicate":True}
        if len(routes)>=24:
            raise Problem("最多保留 24 个模型，请先移除不用的连接。")
        slot = "custom-"+secrets.token_hex(12)
        routes[slot] = route
    return {"slot":slot}


def mount(app,queue,admin):
    @app.post("/v1/studio/model-gateway")
    def gateway(p:Command,c=Depends(admin)):
        try:
            return manage(queue,c,p)
        except PermissionError:
            raise HTTPException(403,"仅限当前私人空间的服务所有者。") from None
        except Problem as exc:
            raise HTTPException(400,str(exc)) from None
        except models.CallError as exc:
            msg = {"auth":"认证失败，请检查凭据和模型权限。","rate":"请求过多或额度不足。",
                   "mismatch":"返回的模型 ID 与选择不一致。","invalid":"模型返回格式不兼容。"}.get(exc.code,"接口请求失败，请检查协议、地址和模型。")
            raise HTTPException(400,msg) from None
        except Exception:
            raise HTTPException(400,"无法完成连接，请检查地址、网络、凭据和协议。") from None
