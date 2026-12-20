"""Temporary two-host learning fixture. No production configuration or provider is used."""
import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import time
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import Recall
import agent_queue
import learn_store
from memory import Encoder, Store
from recall import app_for

OWNER = "synthetic-owner"
PROJECT = "learning-lab"
WHO = PROJECT, OWNER


def write(path, data):
    with path.open("x") as stream:
        json.dump(data, stream)


def profiles(folder, store, port):
    agent_queue.Queue(store, None, providers={})
    url = f"http://127.0.0.1:{port}"
    studio = store.issue(OWNER, PROJECT, "Test Studio", "studio", True)
    write(folder / "studio.json", dict(token=studio, url=url))
    with store.db(True) as db:
        learn_store.bump(db, WHO)
        db.execute("UPDATE learn_settings SET enabled=1,since=?", (int(time.time()),))
    for machine in ("book", "mini"):
        group = folder / machine
        group.mkdir(0o700)
        for channel in ("codex", "hermes"):
            token = store.issue(OWNER, PROJECT, machine + " " + channel, "write", True)
            proof = secrets.token_hex(32)
            client = store.auth(token)["id"]
            with store.db(True) as db:
                learn_store.bind(db, WHO, client, True, channel, "Test " + machine)
                learn_store.pin(db, WHO, client, proof)
            write(group / (channel + ".json"),
                  dict(token=token, url=url, learning=True, learning_proof=proof, capture="off"))
    for name, member, project in (
        ("peer", "synthetic-peer", PROJECT), ("alias", "synthetic-peer", PROJECT),
        ("third", "synthetic-third", "third-lab"), ("other", OWNER, "other-project"),
    ):
        token = store.issue(member, project, name, "write", True)
        write(folder / (name + ".json"), dict(token=token, url=url))
    write(folder / "lab.json", dict(synthetic=True, port=port))


def inspect(folder, action):
    studio = Recall(folder / "studio.json")
    assert studio.capabilities()["member"] == OWNER

    def desk(op="overview", **args):
        return studio.request("studio/learning", dict(op=op, **args))

    deadline = time.monotonic() + 12
    while True:
        stats = desk()
        queue = stats["queue"]
        assert not queue["failed"]
        if not queue["queued"] and not queue["running"]:
            break
        assert time.monotonic() < deadline
        time.sleep(.025)
    result = dict(today=stats["today"], usage=stats["usage"], sources=stats["sources"], total=stats["total"])
    if action == "verify":
        assert stats["usage"]["calls"] == 0
        assert stats["total"] == 4 and stats["today"]["ignored"] == 1
        assert stats["today"]["added"] == 2 and stats["today"]["updated"] == 1
        changed = next(e for e in stats["items"] if e["status"] == "updated")
        uid = changed["note"]
        reader = Recall(folder / "mini" / "hermes.json")
        assert "乙机" in reader.read(uid)["body"] and "甲机" not in reader.read(uid)["body"]
        for group in ("peer", "alias", "third", "other"):
            peer = Recall(folder / (group + ".json"))
            assert not peer.search("海蓝服务")
            assert not peer.request("context", dict(query="海蓝服务部署位置"))["items"]
            try:
                peer.read(uid)
            except Exception as error:
                assert getattr(error, "code", 0) in (403, 404)
            else:
                raise AssertionError("Unexpected cross-identity read")
        desk("undo", ids=[changed["id"]], version=stats["version"])
        assert "甲机" in reader.read(uid)["body"] and "乙机" not in reader.read(uid)["body"]
        desk("restore", ids=[changed["id"]], version=desk()["version"])
        assert "乙机" in reader.read(uid)["body"] and "甲机" not in reader.read(uid)["body"]
        result.update(undo=True, restore=True, isolated_read_checks=12)
    print(json.dumps(result, ensure_ascii=False))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "inspect", "verify"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--port", type=int, default=0)
    opt = parser.parse_args()
    folder = opt.directory.resolve(strict=True)
    assert folder.name.startswith("learning-lab-") and folder.is_dir()
    assert folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077
    marker = folder / "lab.json"
    if marker.exists():
        state = json.loads(marker.read_text())
        assert state["synthetic"] is True
        port = state["port"]
    else:
        assert not any(folder.iterdir()) and opt.mode == "serve"
        port = opt.port
    if opt.mode != "serve":
        return inspect(folder, opt.mode)
    assert not port or 20000 <= port < 65535
    assert opt.model.is_file()
    if (folder / "store").exists():
        assert marker.is_file() and not (folder / "store").is_symlink()
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    port = sock.getsockname()[1]
    store = Store(folder / "store", Encoder(opt.model))
    if not marker.exists():
        profiles(folder, store, port)
    config = uvicorn.Config(app_for(store, port, agent_providers={}), ws="none", log_level="error",
                            proxy_headers=False, access_log=False)
    (folder / "pid").write_text(str(os.getpid()))
    print(json.dumps(dict(port=port, pid=os.getpid(), dims=store.encoder.dims)), flush=True)
    uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    main()
