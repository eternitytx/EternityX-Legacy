"""Synthetic accounts, loopback callback and real role selection. No upstream traffic."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs,urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import agent_models
import chatgpt_login as login
import model_gateway as gw
import model_roles
import test_model_roles
from vault import Vault


class Gateway(unittest.TestCase):
    for name in ("who","proof","enable","mode","key","save","select","settings","reply","configure","info"):
        locals()[name]=getattr(test_model_roles.Roles,name)

    def setUp(self):
        test_model_roles.Roles.setUp(self)
        self.mode("managed")
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path,"home",return_value=home))
        self.enterContext(patch.dict("os.environ", RECALL_PROFILE=str(home)))
        self.vault = Vault(home,initialize=True)
        self.enterContext(patch.object(gw,"eligible",side_effect=lambda queue,who:who==self.who))
        self.args=dict(base="https://example.org/v1/chat/completions",key="demo-key-only",wire="flash",model="demo")
        self.sent=[]
        def mock(url,key,body=None,*args):
            self.sent.append((url,body))
            if not body:
                return b'{"data":[{"id":"demo"},{"id":"demo"},{"id":"bad id"}]}'
            return json.dumps(dict(model="demo",choices=[dict(finish_reason="stop",
                message=dict(role="assistant",content='{"ok":true}'))])).encode()
        self.enterContext(patch.object(gw,"request",side_effect=mock))

    def submit(self,op,**args):
        return gw.manage(self.queue,self.admin,gw.Command(op=op,**args))

    def test_key_and_binding(self):
        self.assertEqual(len(self.submit("list",**self.args)["models"]),1)
        args=self.args | self.submit("test",**self.args)
        for field in ("key","model","base"):
            with self.assertRaises(gw.Problem):
                self.submit("save",**(args|{field:args[field]+"2"}))
        slot=self.submit("save",**args)["slot"]
        self.assertTrue(self.submit("save",**args)["duplicate"])
        self.assertNotIn(args["key"],json.dumps(self.settings()))
        for f in self.vault.directory.iterdir():
            self.assertNotIn(args["key"].encode(),f.read_bytes())
        for role in ("flash","astra"):
            self.select(role,slot)
            with self.store.db() as db:
                m=model_roles.selected(db,self.who,self.queue,role)
            rep=agent_models.role_complete(role,m,dict(system="JSON",text="synthetic"))
            self.assertTrue(rep.item["ok"])
            self.assertEqual(self.sent[-1][0],args["base"])
            with self.assertRaises(gw.Problem):
                self.submit("remove",slot=slot)
            self.select(role,role)
        self.submit("remove",slot=slot)
        self.assertFalse(self.settings()["gateway"]["routes"])
        with self.assertRaises(agent_models.CallError):
            agent_models.role_complete("flash",m,dict(system="JSON",text="synthetic"))

    def test_denied(self):
        with self.assertRaises(PermissionError):
            gw.manage(self.queue,self.writer,gw.Command(op="list",**self.args))
        for raw in ["http://localhost","https://user@host","https://host/v1?key=secret","https://host/../v1"]:
            with self.assertRaises(gw.Problem):
                gw.normalize(raw)
        for host in ("127.0.0.1","169.254.169.254","10.1.2.3","::1","::ffff:127.0.0.1"):
            with self.assertRaises(gw.Problem):
                gw.public_socket((host,443),1)
        self.assertFalse(self.sent)

    def test_callback(self):
        r=self.submit("login")
        pending=login.pending[r["attempt"]]
        self.addCleanup(lambda:pending.update(cancel=True))
        params=parse_qs(urlsplit(r["url"]).query)
        self.assertEqual(params["client_id"],[login.CLIENT])
        self.assertTrue(params["ext_agent_host_id"][0].startswith("urn:uuid:"))
        with httpx.Client(trust_env=False) as http:
            self.assertEqual(http.get(login.CALLBACK,params={"state":"bad"}).status_code,400)
            self.assertTrue(self.submit("poll",attempt=r["attempt"])["waiting"])
            self.assertEqual(http.get(login.CALLBACK,params=dict(state=params["state"][0],
                        code="demo-code",client_id="issued")).status_code,200)
        private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        raw=jwt.encode(dict(iss=login.AUTH,sub="person",aud="issued",exp=int(time.time())+900,
                           nonce=params["nonce"][0]),private,algorithm="RS256",headers={"kid":"test"})
        jwk=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key()))|dict(kid="test")
        def api(url,form=None):
            if "openid-configuration" in url:
                return dict(issuer=login.AUTH,jwks_uri=login.AUTH+"/keys",revocation_endpoint=login.AUTH+"/revoke")
            if url.endswith("/keys"):
                return dict(keys=[jwk])
            if url.endswith("/revoke"):
                self.assertEqual(form["token"],"refresh2")
                return {}
            return dict(access_token="testing",refresh_token="refresh2" if "refresh_token" in form else "refresh1",
                        expires_in=50,scope=login.DIRECT,id_token=raw)
        with patch.object(login,"api",side_effect=api):
            with self.assertRaises(gw.Problem):
                login.verify(raw,"issued","wrong")
            a=self.submit("poll",attempt=r["attempt"])["account"]
            self.assertEqual(login.token(self.who,a),"testing")
            self.assertTrue(self.submit("logout",account=a)["revoked"])
            with self.assertRaises(gw.Problem):
                login.token(self.who,a)
            with self.assertRaises(gw.Problem):
                self.submit("poll",attempt=r["attempt"])
        with self.assertRaises(gw.Problem):
            login.credentials({"scope":"openid"},{})
        self.assertNotIn("testing",json.dumps(self.settings()))

    def test_stream(self):
        with self.assertRaises(gw.Problem):
            login.completed(b'data: {"type":"response.failed"}\n')
        with self.assertRaises(gw.Problem):
            login.completed(b'data: [DONE]\n')
        self.assertEqual(json.loads(login.completed(b'data: {"type":"response.completed","response":{"id":"x"}}\n')),{"id":"x"})

    def test_plan_models_and_streaming(self):
        account="account-one"
        with gw.registry(self.who,True) as s:
            s["accounts"][account]=dict(access="test-access",refresh="test-refresh",expiry=time.time()+3600)
        req = dict(account=account,model="demo")
        with self.assertRaises(gw.Problem):
            self.submit("list",base="https://example.org",**req)
        def respond(url,key,body=None,timeout=None,stream=False):
            self.assertEqual(key,"test-access")
            if not body:
                self.assertEqual(url,gw.OPENAI+"/models")
                return b'{"models":[{"slug":"demo","display_name":"Demo","visibility":"list"},{"slug":"hidden"}]}'
            self.assertEqual(url,gw.OPENAI+"/responses")
            self.assertTrue(stream and body["stream"])
            self.assertFalse(body["store"])
            self.assertNotIn("max_output_tokens",body)
            msg = dict(type="message",role="assistant",status="completed",
                       content=[dict(type="output_text",text='{"ok":true}')])
            event=dict(type="response.completed",response=dict(model="demo",status="completed",output=[msg]))
            return login.completed(b"data: "+json.dumps(event).encode()+b"\n\n")
        with patch.object(gw,"request",side_effect=respond):
            self.assertEqual(self.submit("list",account=account)["models"],[dict(id="demo",label="Demo")])
            saved=self.submit("save",**(req|self.submit("test",**req)))
            self.select("astra",saved["slot"])
            with self.store.db() as db:
                m=model_roles.selected(db,self.who,self.queue,"astra")
            self.assertTrue(agent_models.role_complete("astra",m,dict(system="JSON",text="probe")).item["ok"])
            with gw.registry(self.who,True) as s:
                s["accounts"][account].clear()
            self.assertFalse(self.settings()["roles"]["astra"]["valid"])

    def test_desktop_handoff(self):
        # The session, app claim and loopback proof are three different values.
        with patch.object(login,"HTTPServer",side_effect=AssertionError):
            start=self.submit("login",companion=True)
        attempt=start["attempt"]
        self.addCleanup(login.pending.pop,attempt,None)
        self.assertNotIn("url",start)
        self.assertTrue(self.submit("poll",attempt=attempt)["launching"])
        for claim in (dict(proof=attempt,port=16810),dict(proof=start["ticket"],port=80)):
            with self.assertRaises(gw.Problem):
                login.bridge(claim)
        claim=dict(proof=start["ticket"],port=16810)
        result=login.bridge(claim)
        with self.assertRaises(gw.Problem):
            login.bridge(claim)
        args=parse_qs(urlsplit(result["url"]).query)
        redirect="http://127.0.0.1:16810/auth/callback"
        self.assertEqual(args["redirect_uri"],[redirect])
        self.assertFalse(self.submit("poll",attempt=attempt)["launching"])
        reply=dict(proof=result["proof"],code="test-code",state=args["state"][0],client_id="registered")
        for invalid in (reply|dict(state="wrong"),reply|dict(error="denied"),reply|dict(redirect_uri="wrong")):
            with self.assertRaises(gw.Problem):
                login.bridge(invalid)
        self.assertTrue(login.bridge(reply)["received"])
        with self.assertRaises(gw.Problem):
            login.bridge(reply)
        with patch.object(login,"exchange",return_value=dict(scope=login.DIRECT,id_token="demo",
                   refresh_token="ref",access_token="token",expires_in=3600)) as exchange, patch.object(login,"verify",return_value="sub"):
            self.assertTrue(self.submit("poll",attempt=attempt)["account"])
            self.assertEqual(exchange.call_args.args[0]["redirect_uri"],redirect)
        start=self.submit("login",companion=True)
        self.submit("cancel",attempt=start["attempt"])
        with self.assertRaises(gw.Problem):
            login.bridge(dict(proof=start["ticket"],port=16810))
