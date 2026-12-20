"""Rehearse the six Recall branches in a disposable clone with synthetic records only."""

import argparse
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRANCHES = ("memory-core", "bridge", "learning", "retrieval", "studio", "storage")
GROUP = {"topic": "青枫", "branch": "main"}


def assemble(tmp, include_parallel):
    repo = tmp / "combined.git"
    subprocess.run(["git", "clone", "-q", "--bare", "--no-hardlinks", ROOT, repo], check=True)

    def git(*args):
        return subprocess.check_output(
            [
                "git",
                "-C",
                repo,
                "-c",
                "user.name=Recall test",
                "-c",
                "user.email=test@localhost.invalid",
                *args,
            ],
            text=True,
        ).strip()

    refs = ["feature/" + key for key in BRANCHES]
    if include_parallel:
        refs.append("codex/recall-parallel")
    revisions = {ref: git("rev-parse", "--verify", "refs/heads/" + ref) for ref in refs}
    print(json.dumps(revisions), flush=True)
    head = revisions[refs[0]]
    for ref in refs[1:]:
        revision = revisions[ref]
        try:
            tree = git("merge-tree", "--write-tree", head, revision)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"Integration conflict at {ref}\n{exc.output}") from exc
        head = git("commit-tree", tree, "-p", head, "-p", revision, "-m", "Temporary test " + ref)
    print("Clean integration tree", git("rev-parse", head + "^{tree}"), flush=True)
    target = tmp / "src"
    target.mkdir()
    archive = tmp / "src.tar"
    git("archive", "-o", archive, head)
    subprocess.run(["tar", "-xf", archive, "-C", target], check=True)
    return target


def start_fixture(tmp, source, model):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    instance = secrets.token_hex(12)
    env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG") if k in os.environ}
    env.update(
        RECALL_MODEL=str(model),
        RECALL_HOME=str(tmp / "source"),
        RECALL_PORT=str(port),
        RECALL_INSTANCE=instance,
        TMPDIR=str(tmp),
    )
    process = subprocess.Popen([sys.executable, "-B", "recall.py", "serve"], cwd=source, env=env)
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        for _ in range(200):
            if process.poll() is not None:
                raise RuntimeError("Local fixture stopped")
            try:
                with client.open(url + "/health", timeout=1) as response:
                    if json.load(response).get("instance") == instance:
                        return process, url
            except OSError:
                pass
            time.sleep(0.1)
        raise RuntimeError("Local fixture did not start")
    except BaseException:
        stop_fixture(process)
        raise


def stop_fixture(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=6)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def exercise(tmp, url, ui):
    import dossier
    from dossier_delta import create, rebuild
    from dossier_export import export, verify
    from dossier_restore import restore

    from adapters import Recall
    from memory import Store

    store = Store(tmp / "source", None)

    def client(name, grant="write", user="owner"):
        key = store.issue(user, "demo", name, grant, True)
        config = tmp / (name + ".json")
        config.write_text(json.dumps({"url": url, "token": key, "capture": "explicit"}))
        return Recall(config)

    first, second, admin = client("Hermes"), client("Codex"), client("Studio", "studio")
    observer = client("Read-only check", "read")
    peer = client("Peer", "read", user="other")
    assert "recall_handoff" in first.capabilities()["tools"]
    first.submit_project_event(
        topic=GROUP["topic"],
        branch="other",
        title="其他分支",
        body="独立发布",
        stage="released",
        evidence="记录三",
        session_id="lab",
        event_id="other",
        consent=True,
    )

    def submit(host, title, body, evidence, expected):
        event = dict(
            **GROUP,
            session_id="lab",
            event_id=title,
            title=title,
            body=body,
            stage="decided",
            evidence=evidence,
            consent=True,
        )
        item = host.submit_project_event(**event)
        assert item["status"] == expected and item["scope"] == "private"
        assert host.submit_project_event(**event)["id"] == item["id"]
        return item["id"]

    original = submit(first, "部署方案", "服务目前运行在甲主机", "会议一", "active")
    candidate = submit(second, "调整建议", "服务已改到乙主机", "会议二", "draft")
    selector = dict(**GROUP, focus="服务", budget=1024)
    assert not peer.handoff(**selector)["items"]

    def check(uid, absent):
        result = second.handoff(**selector)
        assert result["release"] == "unknown" and absent not in result["text"]
        assert [item["id"] for item in result["items"]] == [uid]

    check(original, "乙主机")
    if ui:
        ui.mkdir(mode=0o700, parents=True, exist_ok=False)
        for theme in ("a", "b"):
            admin.request(
                "studio/preferences",
                {
                    "theme": theme,
                    "mode": "dark" if theme == "a" else "light",
                    "view": 0,
                },
            )
            tickets = [
                store.issue("owner", "demo", "Studio", "ticket", True, False, 120, register=False)
                for _ in range(2)
            ]
            lab = {
                "url": url,
                "reader": observer.token,
                "selector": selector,
                "original": original,
                "candidate": candidate,
                "tickets": tickets,
                "out": str(ui),
                "theme": theme,
            }
            subprocess.run(
                ["node", ROOT / "tests/parallel_review.cjs"],
                check=True,
                input=json.dumps(lab),
                text=True,
                timeout=60,
            )
            check(original, "乙主机")

    def expect_error(client, endpoint, payload, status):
        try:
            client.request(endpoint, payload)
        except urllib.error.HTTPError as exc:
            exc.close()
            assert exc.code == status
        else:
            raise AssertionError("Unexpected write or unauthorized access")

    def export_to(directory):
        return export(store.root, first.path, directory)["manifest_sha256"]

    base = tmp / "base"
    baseline = export_to(base)
    (item,) = admin.request("studio/reviews")["items"]
    (match,) = item["matches"]
    assert item["rule"] == "conflict" and match["note"]["id"] == original
    assert match["rule"] == "property_conflict"
    before = match["note"]["revision"]
    decision = {
        "id": candidate,
        "revision": item["candidate"]["revision"],
        "action": "replace",
        "target_id": original,
        "target_revision": before,
    }
    resolve, undo = "studio/reviews/resolve", "studio/reviews/undo"
    expect_error(second, resolve, decision, 403)
    expect_error(admin, resolve, dict(decision, target_revision=before + 1), 409)
    receipt = admin.request(resolve, decision)["receipt"]
    expect_error(admin, resolve, decision, 409)
    check(candidate, "甲主机")
    versions = admin.request("studio/record-history/" + original)["items"]
    assert versions[0]["status"] == "archived" and versions[0]["revision"] == before + 1
    assert versions[1]["status"] == "active" and versions[1]["record"]["evidence"] == "会议一"
    point = dict(**GROUP, as_of=versions[1]["updated"])
    past = admin.request("studio/timeline", point)
    assert original not in {n["id"] for n in past["items"]}
    print("Review version guards, current handoff, archived evidence and timeline privacy OK")

    target = tmp / "target"
    after = export_to(target)
    pins = {"base_sha256": baseline, "target_sha256": after, "project": "demo", "owner": "owner"}
    delta, rebuilt = tmp / "changes", tmp / "rebuilt"
    report = create(base, target, delta, **pins)
    assert report["upsert"] == report["remove"] == 1
    difference = json.loads((delta / "delta.json").read_text())
    assert difference["remove"] == [original] and difference["upsert"][0]["id"] == candidate
    assert "甲主机" not in json.dumps(difference, ensure_ascii=False)
    assert rebuild(base, delta, rebuilt, **pins) == report
    assert verify(rebuilt, after)["count"] == 2
    assert {f.name: f.read_bytes() for f in target.iterdir()} == {
        f.name: f.read_bytes() for f in rebuilt.iterdir()
    }
    restored = tmp / "restored"
    restore(rebuilt, restored, sha256=after, project="demo", owner="owner")
    reopened = Store(restored, None)
    try:
        reopened.auth(first.token)
    except PermissionError:
        pass
    else:
        raise AssertionError("Old credential worked on new database")
    reader = reopened.auth(reopened.issue("owner", "demo", "Trial", "read", True))
    notes = [
        n for n in dossier.current(reopened, reader)["items"] if n["record"]["branch"] == "main"
    ]
    assert len(notes) == 1 and notes[0]["id"] == candidate
    assert notes[0]["record"]["evidence"] == "会议二" and notes[0]["client"] == "Codex"
    print(
        "Incremental rebuild, byte equality, fresh credential and decision in reopened archive OK"
    )

    assert admin.request(undo, {"receipt": receipt})["undone"]
    expect_error(admin, undo, {"receipt": receipt}, 409)
    check(original, "乙主机")
    current = admin.request("studio/record-history/" + original)["items"]
    assert current[0]["revision"] == before + 2 and current[0]["status"] == "active"
    assert current[0]["record"] == versions[1]["record"]
    print("Undo, replay rejection and restored active decision OK")


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--ui", type=Path, help="A new directory for optional Chrome evidence")
    parser.add_argument("--six-only", action="store_true", help="Exclude codex/recall-parallel")
    args = parser.parse_args()
    model = args.model.resolve(strict=True)
    with tempfile.TemporaryDirectory(dir=args.scratch, prefix="recall-branches-") as directory:
        tmp = Path(directory).resolve()
        source = assemble(tmp, not args.six_only)
        sys.path.insert(0, str(source))
        process, url = start_fixture(tmp, source, model)
        try:
            exercise(tmp, url, args.ui.absolute() if args.ui else None)
        finally:
            stop_fixture(process)


if __name__ == "__main__":
    main()
