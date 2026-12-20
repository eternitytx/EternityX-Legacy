"""Sign in with ChatGPT for a personal, self-hosted Recall installation."""
import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from model_gateway import OPENAI, Problem, registry

AUTH = "https://auth.openai.com"
CALLBACK = "http://127.0.0.1:1455/auth/callback"
DIRECT = "chatgpt.tokens.use.direct"
CLIENT = "dynamic_agent_client"
LOCK = threading.Lock()
pending = {}


def api(url,form=None):
    if not url.startswith(AUTH+"/"):
        raise Problem("授权端点无效。")
    with httpx.Client(timeout=10,trust_env=False,follow_redirects=False) as client:
        res = client.post(url,data=form) if form else client.get(url)
        res.raise_for_status()
        return res.json() if res.content else {}


def discovery():
    doc = api(AUTH+"/.well-known/openid-configuration")
    if doc["issuer"].rstrip("/")!=AUTH:
        raise Problem("授权服务身份无效。")
    return doc


def verify(raw,client,nonce):
    doc = discovery()
    kid = jwt.get_unverified_header(raw)["kid"]
    jwk, = [k for k in api(doc["jwks_uri"])["keys"] if k["kid"]==kid and k.get("use","sig")=="sig"]
    claims = jwt.decode(raw,jwt.PyJWK.from_dict(jwk).key,algorithms=["RS256"],
                        audience=client,issuer=doc["issuer"],
                        options={"require":["iss","sub","aud","exp","nonce"]})
    if (not claims["sub"] or not hmac.compare_digest(claims["nonce"],nonce)
            or claims.get("azp",client)!=client):
        raise Problem("授权身份校验失败。")
    return claims["sub"]


def credentials(data,old):
    if DIRECT not in data.get("scope",old.get("scope","")).split():
        raise Problem("未获得 ChatGPT 套餐使用权限，请核对账号与授权范围。")
    fresh = dict(old,access=data["access_token"],refresh=data.get("refresh_token") or old.get("refresh"),
                 scope=data.get("scope",old.get("scope")),expiry=time.time()+int(data["expires_in"]))
    if not fresh["refresh"] or not fresh["access"] or fresh["expiry"]<=time.time():
        raise Problem("授权不完整，请重新登录。")
    return fresh


def exchange(form):
    return api(AUTH+"/api/accounts/oauth/token",dict(form,resource=OPENAI))


def token(who,account):
    with registry(who) as state:
        a = state["accounts"].get(account,{})
        if not a.get("refresh"):
            raise Problem("请重新登录 ChatGPT。")
        if a["expiry"]>time.time()+90:
            return a["access"]
    # Single writer across workers, including refresh token rotation.
    with registry(who,True) as state:
        a = state["accounts"][account]
        if not a.get("refresh"):
            raise Problem("请重新登录 ChatGPT。")
        if a["expiry"]<=time.time()+90:
            data = exchange(dict(grant_type="refresh_token",client_id=a["client"],refresh_token=a["refresh"]))
            state["accounts"][account] = a = credentials(data,a)
        return a["access"]


def completed(raw):
    for line in raw.splitlines():
        if not line.startswith(b"data:"):
            continue
        part = line[5:].strip()
        if part==b"[DONE]":
            break
        event = json.loads(part)
        if event["type"]=="response.completed":
            return json.dumps(event["response"]).encode()
        if event["type"] in ("error","response.failed","response.incomplete"):
            break
    raise Problem("ChatGPT 未完成响应，请检查套餐用量与模型权限。")


class Callback(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def do_GET(self):
        target = urlsplit(self.path)
        query = parse_qs(target.query,max_num_fields=12)
        p = self.server.flow
        valid = (self.headers.get("Host")=="127.0.0.1:1455" and target.path=="/auth/callback"
                 and query.get("state")==[p["state"]] and time.monotonic()<p["until"])
        if valid:
            p["result"] = {k:v[0] for k,v in query.items() if len(v)==1 and k in ("client_id","code","error")}
        self.send_response(200 if valid else 400)
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'")
        self.send_header("Content-Type","text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(("已收到回调，请回到 Recall 查看授权结果。" if valid else "授权请求无效。").encode())


def start(who,uid,account,companion=False):
    with registry(who,True) as s:
        a = s["accounts"][account] if account else {}
        if not account and len(s["accounts"])>=6:
            raise Problem("已达到账号上限，请使用已有注册。")
    p = dict(who=who,uid=uid,account=account,prior=a.get("client"),until=time.monotonic()+300,
             state=secrets.token_urlsafe(32),verifier=secrets.token_urlsafe(48),nonce=secrets.token_urlsafe(32))
    args = dict(response_type="code",client_id=p["prior"] or CLIENT,ext_agent_host_id=s["host"],
                scope="openid profile email offline_access resource.invoke "+DIRECT,resource=OPENAI,
                redirect_uri=CALLBACK,state=p["state"],nonce=p["nonce"],code_challenge_method="S256",
                code_challenge=base64.urlsafe_b64encode(hashlib.sha256(p["verifier"].encode()).digest()).decode().rstrip("="))
    if not p["prior"]:
        args["agent_name_hint"]="Recall"
    attempt = secrets.token_urlsafe(24)
    with LOCK:
        for k in list(pending):
            if pending[k]["until"]<=time.monotonic():
                pending.pop(k)
        if pending:
            raise Problem("已有登录请求，请先完成或取消，最长等待 5 分钟。")
        if companion:
            ticket = secrets.token_urlsafe(32)
            pending[attempt] = dict(p, ticket=ticket, args=args)
            return dict(attempt=attempt, ticket=ticket)
        try:
            server = HTTPServer(("127.0.0.1",1455),Callback)
        except OSError:
            raise Problem("本机回调端口 1455 已被占用，请稍后再试。") from None
        pending[attempt] = server.flow = p
    def listen():
        with server:
            server.timeout = .3
            while time.monotonic()<p["until"] and "result" not in p and not p.get("cancel"):
                server.handle_request()
    threading.Thread(target=listen,daemon=True).start()
    return dict(attempt=attempt,url=AUTH+"/api/accounts/authorize?"+urlencode(args))


def bridge(payload):
    """One-time handoff. Never accepts a session, a target URL or a bearer token."""
    if not isinstance(payload,dict):
        raise Problem("invalid")
    key = payload.get("proof")
    if not isinstance(key,str) or not key.isascii() or len(key)!=43:
        raise Problem("invalid")
    with LOCK:
        for p in pending.values():
            if p["until"]<=time.monotonic() or "result" in p:
                continue
            if hmac.compare_digest(key,p.get("ticket","")):
                port = payload.get("port")
                if set(payload)!={"port","proof"} or type(port)!=int or not 1024<=port<=65535:
                    break
                p["redirect"] = f"http://127.0.0.1:{port}/auth/callback"
                args=p.pop("args")
                args["redirect_uri"]=p["redirect"]
                del p["ticket"]
                p["proof"]=secrets.token_urlsafe(32)
                return dict(url=AUTH+"/api/accounts/authorize?"+urlencode(args),proof=p["proof"])
            if hmac.compare_digest(key,p.get("proof","")):
                if (set(payload)-{"proof","state","client_id","code","error"}
                        or any(not isinstance(v,str) or not v.isascii() for v in payload.values())
                        or not hmac.compare_digest(payload.get("state",""),p["state"])
                        or bool(payload.get("error"))==bool(payload.get("code"))):
                    break
                p["result"]={k:v for k,v in payload.items() if k in ("code","client_id","error")}
                del p["proof"]
                return {"received":True}
    raise Problem("invalid")


def finish(who,p,authorize):
    result = p["result"]
    client = result.get("client_id",p["prior"])
    if ("error" in result or not result.get("code") or not client or client==CLIENT
            or p["prior"] and p["prior"]!=client):
        raise Problem("未完成 ChatGPT 授权，原连接保持不变。")
    data = exchange(dict(grant_type="authorization_code",client_id=client,code=result["code"],
                         code_verifier=p["verifier"],redirect_uri=p.get("redirect",CALLBACK)))
    sub = verify(data["id_token"],client,p["nonce"])
    fresh = credentials(data,dict(client=client,sub=sub))
    authorize()
    with registry(who,True) as s:
        accounts = s["accounts"]
        account = p["account"] or secrets.token_hex(8)
        if p["prior"]:
            if accounts[account]["client"]!=client or accounts[account]["sub"]!=sub:
                raise Problem("登录账号不匹配，原连接保持不变。")
        elif any(a["client"]==client for a in accounts.values()):
            raise Problem("请从已有账号重新登录。")
        accounts[account]=fresh
    return dict(account=account,welcome=not p["prior"])


def manage(who,uid,c,authorize):
    if c.op=="login":
        return start(who,uid,c.account,c.companion)
    if c.op=="logout":
        with registry(who,True) as s:
            a=s["accounts"][c.account]
            s["accounts"][c.account]=dict(client=a["client"],sub=a["sub"])
        for n in range(2):
            try:
                api(discovery()["revocation_endpoint"],dict(token=a["refresh"],client_id=a["client"],
                                                           token_type_hint="refresh_token"))
                return {"revoked":True}
            except Exception:
                if not n:
                    time.sleep(.4)
        return {"revoked":False}
    with LOCK:
        p=pending.get(c.attempt)
        if not p or p["who"]!=who or p["uid"]!=uid:
            raise Problem("登录请求无效或已失效。")
        if c.op=="cancel" or p["until"]<=time.monotonic():
            pending.pop(c.attempt)
            p["cancel"]=True
            if c.op=="cancel":
                return {"cancelled":True}
            raise Problem("登录超时，请检查本地回调连接。")
        if "result" not in p:
            return {"waiting":True,"launching":"ticket" in p}
        pending.pop(c.attempt)
    return finish(who,p,authorize)
