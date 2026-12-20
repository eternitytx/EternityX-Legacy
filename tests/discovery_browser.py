"""Exercise actual local learning workers, Studio and private client handoff on synthetic data."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from uuid import uuid4

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from memory import Store
from recall import app_for
from test_store import Stub


def run():
    with tempfile.TemporaryDirectory() as lab, socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        store = Store(lab, Stub())
        admin = store.issue("A","Lab","Studio","studio",True)
        keys = {k: store.issue("A","Lab",k,"write",True) for k in ("codex","hermes")}
        app = app_for(store, port, agent_providers={})
        server = uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=port,access_log=False,log_level="error"))
        thread = threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.04)
            assert server.started
            with httpx.Client(base_url=f"http://127.0.0.1:{port}/v1/",trust_env=False) as c:
                def post(path,key=admin,**body):
                    res=c.post(path,headers={"Authorization":"Bearer "+key},json=body)
                    res.raise_for_status()
                    return res.json()

                def change(op, **params):
                    v=post("studio/learning",op="overview")["version"]
                    post("studio/learning",op=op,version=v,**params)

                change("settings", enabled=True,policy="balanced",threshold=.94,model="rules")
                for channel,key in keys.items():
                    change("client",enabled=True,channel=channel,device="Lab",client=store.auth(key)["id"])
                version=post("studio/discovery",op="overview")["version"]
                post("studio/discovery",op="enable",version=version)

                def learn(channel, text):
                    result=post("learning",keys[channel],channel=channel,occurred_at=int(time.time()),
                                event_id=uuid4().hex*2,items=[dict(origin="user",snippet="记住："+text)])
                    assert result["accepted"]==1, result

                learn("codex","青枫项目的报表部署方案采用甲机。")
                learn("hermes","青枫项目的报表部署方案保留备份。")
                for _ in range(90):
                    snapshot=post("studio/discovery",op="overview")
                    if any(g["active"] == 2 for g in snapshot["groups"]):
                        break
                    time.sleep(.3)
                else:
                    raise AssertionError((snapshot, post("studio/learning",op="overview")["items"]))
                for key in keys.values():
                    hand=post("handoff",key,topic="青枫")
                    assert len(hand["items"])==2 and hand["release"]=="unknown",hand
                subprocess.run(["node",str(Path(__file__).with_name("discovery_live.cjs"))],
                               input=json.dumps([port,admin]),text=True,check=True,timeout=60)
                print("Local Codex and Hermes learning API, incremental worker, private handoff and Studio passed.")
        finally:
            server.should_exit=True
            thread.join(10)


if __name__=="__main__":
    run()
