"""F15 disposable loopback fixture. Run with -I -B, never with personal profiles."""
import argparse
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import re
import socket
import stat
import sys
import tempfile
import threading
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
QUERY = "青枫"
BODY = "试验地点甲机"
DRAFT = dict(title="青枫补充", body="待核验", event_id="f15-one")
READ = {"recall_capabilities", "recall_search", "recall_read"}


def require(value):
    if not value:
        raise ValueError("fixture_unavailable")


def private(path):
    info = path.lstat()
    require(path.is_absolute() and path.resolve(strict=True) == path and info.st_uid == os.getuid()
            and stat.S_ISDIR(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o700)


def save(path, data):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as stream:
        json.dump(data, stream)
    os.replace(stream.name, path)


def client(base, role):
    from adapters import mcp_stdio

    session, = base.glob("session-*")
    private(session)
    profile = session / (role + ".json")
    info = profile.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600)
    require(re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", json.loads(profile.read_text())["url"]))
    report = session / (role + "-" + uuid.uuid4().hex + ".proof")
    flags = set()
    expected = READ | ({"recall_propose"} if role == "writer" else set())

    def mark(flag):
        flags.add(flag)
        save(report, sorted(flags))

    # Observe the real SDK handler in this one stdio process. Preserve all
    # dispatch decisions, responses and errors. No argument or reply logging.
    class Observed(mcp_stdio.RecallMCP):
        async def list_tools(self):
            tools = await super().list_tools()
            if {t.name for t in tools} == expected:
                mark("tools")
            return tools

        async def call_tool(self, name, arguments):
            search = name == "recall_search" and arguments.get("query") == QUERY
            propose = name == "recall_propose" and all(arguments.get(k) == v for k, v in DRAFT.items())
            try:
                result = await super().call_tool(name, arguments)
            except Exception:
                if role == "writer" and (session / "revoked").is_file():
                    if search:
                        mark("denied_search")
                    if propose:
                        mark("denied_propose")
                raise
            blocks = result[0] if isinstance(result, tuple) else result
            data = json.loads(blocks[0].text)
            if search and any(item["id"] == seed for item in data["items"]):
                mark("search")
            if name == "recall_read" and arguments.get("memory_id") == seed and data.get("body") == BODY:
                mark("read")
            if propose and data.get("status") == "draft" and data.get("scope") == "private":
                mark("draft")
            return result

    seed = json.loads((session / "seed").read_text())
    mcp_stdio.RecallMCP = Observed
    server = mcp_stdio.create(profile)
    for name in ("recall_ask", "recall_handoff", "recall_propose_project"):
        if name != "recall_propose_project" or role == "writer":
            server.remove_tool(name)
    server.run(transport="stdio")


def complete(session, role, needed):
    return any(needed <= set(json.loads(path.read_text())) for path in session.glob(role + "-*.proof"))


def serve(session, sock):
    import uvicorn
    from starlette.responses import Response
    from test_store import Stub
    from memory import Store
    from recall import app_for

    store = Store(session / "store", Stub())
    owner = store.auth(store.issue("member", "lab", "Studio", "studio", True))
    writer = store.issue("member", "lab", "Bridge", "write", True)
    uid = store.auth(writer)["id"]
    note = store.save(owner, dict(title=QUERY, body=BODY, kind="fact"))
    save(session / "seed", note["id"])
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    app = app_for(store, port, agent_providers={})
    refused = set()
    routes = {("GET", "/v1/capabilities"), ("POST", "/v1/search"),
              ("GET", "/v1/memories/" + note["id"]), ("POST", "/v1/memories")}

    @app.middleware("http")
    async def restrict(request, call_next):
        route = request.method, request.url.path
        if route not in routes:
            return Response(status_code=404)
        response = await call_next(request)
        if (response.status_code in (401, 403) and (session / "revoked").is_file()
                and request.headers.get("authorization") == "Bearer " + writer):
            refused.add(route)
        return response

    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", access_log=False, ws="none",
                                          proxy_headers=False, log_config=None))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 12
        while not server.started:
            require(thread.is_alive() and time.monotonic() < deadline)
            time.sleep(.02)
        save(session / "writer.json", dict(url=url, token=writer))
        print('{"status":"ready"}', flush=True)
        checks = {"tools", "search", "read"}
        initial = checks | {"draft"}
        for line in sys.stdin:
            command = line.strip()
            if command == "quit":
                break
            with store.db(True) as db:
                rows = db.execute("SELECT scope,status,title,body FROM notes WHERE id<>?", (note["id"],)).fetchall()
                draft = len(rows) == 1 and tuple(rows[0]) == ("private", "draft", DRAFT["title"], DRAFT["body"])
                before = draft and complete(session, "writer", initial)
                if command == "revoke" and before:
                    db.execute("DELETE FROM clients WHERE id=?", (uid,))
                revoked = not db.execute("SELECT 1 FROM clients WHERE id=?", (uid,)).fetchone()
            if revoked and not (session / "revoked").exists():
                save(session / "revoked", True)
            denied = (revoked and before and complete(session, "writer", initial | {"denied_search", "denied_propose"})
                      and ("POST", "/v1/search") in refused and bool(refused & {
                          ("GET", "/v1/capabilities"), ("POST", "/v1/memories")}))
            reader = session / "reader.json"
            if command == "downgrade" and denied and not reader.exists():
                save(reader, dict(url=url, token=store.issue("member", "lab", "Reader", "read", True)))
            readonly = reader.exists() and complete(session, "reader", checks)
            print(json.dumps(dict(writer=before, revoked=revoked, same_session_denied=denied,
                                  reader_ready=reader.exists(), read_only=readonly,
                                  one_private_draft=draft, passed=denied and readonly)), flush=True)
    finally:
        server.should_exit = True
        thread.join(6)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "writer", "reader"))
    parser.add_argument("lab", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    private(args.lab)
    if args.mode == "serve":
        require(not any(args.lab.iterdir()))
    sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
    logging.disable(logging.CRITICAL)
    prefix = "session-" if args.mode == "serve" else "process-"
    with tempfile.TemporaryDirectory(prefix=prefix, dir=args.lab) as folder:
        os.environ.clear()
        os.environ.update(HOME=folder, TMPDIR=folder, PATH="/usr/bin:/bin", PYTHONNOUSERSITE="1")
        tempfile.tempdir = folder
        os.chdir(folder)
        if args.mode == "serve":
            with closing(socket.socket()) as sock:
                serve(Path(folder), sock)
        else:
            client(args.lab, args.mode)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit("临时联验未完成，请核对工作目录及操作顺序。")
