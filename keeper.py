"""Studio control plane and opt-in, evidence-bound consult. No API changes to local ask."""

import json
import re
import time

from fastapi import Depends, HTTPException
from pydantic import ValidationError

import agent_models as models
import agent_policy as policy
import agent_queue as jobs
import agent_tools as tools
import keeper_state as state
from adapters import ask_api
from adapters.recall.ask import AskError
from memory import new_id, stamp
from studio_agent import Start
from file_guard import local_scan

WAIT_SECONDS = 80


def report(db, who):
    limits = policy.read(db, who)
    rows = []
    for raw in db.execute(
        """SELECT l.day,l.provider,COALESCE(d.returned_model,l.model) model,l.project,
        CASE WHEN pc.kind='question' THEN '图片问答' WHEN pc.kind='index' THEN '图片识别'
             WHEN e.id IS NOT NULL THEN '自动记忆'
             WHEN m.job IS NOT NULL THEN '全局整理 · ' || m.task ELSE COALESCE(j.goal,'unknown') END goal, count(*) calls, sum(l.status='ok') ok,
        sum(input_tokens) inputs,sum(output_tokens) outputs,
        sum(total_tokens IS NULL) missing,sum(elapsed_ms) ms
        FROM agent_ledger l LEFT JOIN agent_jobs j ON j.id=l.job AND j.project=l.project AND j.owner=l.owner
        LEFT JOIN managed_tasks m ON m.job=l.job AND m.project=l.project AND m.owner=l.owner
        LEFT JOIN picture_calls pc ON pc.job=l.job
        LEFT JOIN learn_events e ON e.id=l.job AND e.project=l.project AND e.owner=l.owner
        LEFT JOIN agent_dispatch d ON d.job=l.job AND d.provider=l.provider
        WHERE l.project=? AND l.owner=? GROUP BY 1,2,3,4,5 ORDER BY 1 DESC,2,3,5""",
        who,
    ):
        row = dict(raw, cost=None)
        rate = getattr(limits, row["provider"])
        if not row["missing"] and rate.input_rate is not None and rate.output_rate is not None:
            row["cost"] = round(
                (row["inputs"] * rate.input_rate + row["outputs"] * rate.output_rate) / 1e6,
                6,
            )
        rows.append(row)
    return dict(rows=rows)


def provider_health(db, who, providers):
    """Last observed attempt for this identity, never a proactive cloud probe."""
    history = {}
    for key in models.PROVIDERS:
        row = db.execute(
            """SELECT d.started, l.status, d.returned_model, d.diagnostic
               FROM agent_ledger l LEFT JOIN agent_dispatch d
               ON d.job=l.job AND d.provider=l.provider
               WHERE l.project=? AND l.owner=? AND l.provider=?
               ORDER BY l.seq DESC LIMIT 1""",
            (*who, key),
        ).fetchone()
        last, status, model, diagnostic = row or (None,) * 4
        history[key] = dict(
            configured=key in providers,
            last=last,
            status=status,
            model=model,
            diagnostic=diagnostic,
        )
    return history


def overview(db, queue, actor):
    import adaptation
    from http_api import VERSION

    who = actor["project"], actor["user"]
    providers = queue.providers_for(who)
    return dict(
        release=VERSION,
        health=provider_health(db, who, providers),
        worker=queue.status(db, who),
        events=[
            dict(r)
            for r in db.execute(
                """SELECT time,kind,detail FROM keeper_events
            WHERE project=? AND owner=? ORDER BY rowid DESC LIMIT 100""",
                who,
            )
        ],
        goals=[
            dict(r)
            for r in db.execute(
                """SELECT id,text,state FROM keeper_goals
            WHERE project=? AND owner=? ORDER BY state='open' DESC,rowid DESC""",
                who,
            )
        ],
        usage=policy.overview(db, who, providers)["usage"],
        providers=models.describe(providers),
        automation=state.settings(db, who, providers),
        clients=state.clients(db, who),
        optimization=adaptation.tune(db, actor),
    )


def local(store, actor, question):
    import adaptation

    start = time.monotonic()
    result = ask_api.collect(store, actor, question.model_dump())
    if actor["private"]:
        with store.db() as db:
            if not db.execute(
                "SELECT 1 FROM keeper_settings WHERE project=? AND owner=? AND enabled=1",
                (actor["project"], actor["user"]),
            ).fetchone():
                return result
        with store.db(True) as db:
            if not db.execute(
                "SELECT 1 FROM keeper_settings WHERE project=? AND owner=? AND enabled=1",
                (actor["project"], actor["user"]),
            ).fetchone():
                return result
            adaptation.observe(
                db,
                actor,
                dict(
                    hits=len(result["sources"]),
                    needs_review=result["needs_review"],
                    ms=(time.monotonic() - start) * 1000,
                ),
            )
    return result


def require_grant(db, queue, actor):
    who = actor["project"], actor["user"]
    providers = queue.providers_for(who)
    if (
        actor.get("network")
        and not db.execute(
            "SELECT 1 FROM network_grants WHERE client_id=?", (actor["id"],)
        ).fetchone()
    ):
        raise PermissionError("网络访问权限已撤销。")
    if not actor["private"] or not state.permitted(db, who, providers, actor["id"]):
        raise PermissionError("当前凭证未获云端咨询许可或授权已失效。")
    return who, providers


def schedule(db, queue, actor, question, answer):
    """Select only candidates already retrieved in this request. No arbitrary note IDs."""
    who, providers = require_grant(db, queue, actor)
    mode = "flash" if question.depth == "smart" else "progressive"
    chosen = []
    preview = None
    for index, s in enumerate(answer["sources"], 1):
        if s["scope"] != "private":
            continue
        try:
            (note,) = tools.load(db, who, [(s["id"], s["revision"])])
            if note["status"] != "active":
                raise tools.Obsolete
            policy.ensure_allowed(db, who, [note])
            preview = models.preview(
                [n for _, n in chosen] + [note],
                "question",
                mode,
                providers,
                question.query,
            )
        except (PermissionError, ValueError, tools.Obsolete):
            continue
        chosen.append((index, note))
    if not chosen:
        return None, []
    cmd = Start(
        op="run",
        goal="question",
        question=question.query,
        mode=mode,
        notes=[dict(id=n["id"], revision=n["revision"]) for _, n in chosen],
        request_id=new_id(),
        fingerprint=preview["fingerprint"],
        consent=True,
    )
    uid = jobs.submit(db, actor, cmd, queue)["id"]
    db.execute("INSERT INTO keeper_requests VALUES(?,?)", (uid, actor["id"]))
    state.record(db, who, "云端咨询", f"已提交 {len(chosen)} 条经筛选的私人来源。")
    return uid, [index for index, _ in chosen]


def compose(row, steps, indices, result):
    """Map checked evidence back to the original source numbering. Never upgrade weak local evidence."""
    payload = json.loads(row["result"] or "{}")
    route = payload.get("route", {})
    result["steps"].extend(
        f"{s['provider']} · {s.get('diagnostic') or s['status']} · {s['elapsed_ms']} ms"
        for s in steps
    )
    if (
        row["state"] != "ready"
        or route.get("outcome") not in models.PROVIDERS
        or not payload.get("answers")
    ):
        result["steps"].append("云端未提供可核验结论，保留本地结果。")
        return result
    lines = []
    for entry in payload["answers"]:
        cited = sorted({indices[e["source"] - 1] for e in entry["evidence"]})
        lines.append(entry["body"] + " " + "".join(f"[{i}]" for i in cited))
    result["answer"] = ("候选原文，仍需核对。\n" if result["needs_review"] else "") + "\n".join(
        lines
    )
    result["steps"].append("已复核原句和来源版本。")
    return result


def consult(queue, actor, question):
    store = queue.store
    with store.db() as db:
        who, _ = require_grant(db, queue, actor)
    result = local(store, actor, question)
    if (
        question.depth == "fast"
        or not result["sources"]
        or (question.depth == "auto" and not result["needs_review"])
    ):
        with store.db() as db:
            require_grant(db, queue, actor)
        result["steps"].append("本次仅在本地检索。")
        return result
    with store.db(True) as db:
        uid, indices = schedule(db, queue, actor, question, result)
    if not uid:
        result["steps"].append("没有适合发送的授权原文，本次仅在本地检索。")
        return result
    queue.wake[True].set()
    try:
        return wait_for_evidence(queue, actor, uid, indices, result)
    finally:
        queue.questions.pop(uid, None)


def wait_for_evidence(queue, actor, uid, indices, result):
    store = queue.store
    who = actor["project"], actor["user"]
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline and not queue.stop.wait(0.1):
        with store.db() as db:
            db.execute("BEGIN")
            require_grant(db, queue, actor)
            row = db.execute(
                "SELECT * FROM agent_jobs WHERE id=? AND project=? AND owner=?",
                (uid, *who),
            ).fetchone()
            if not row or row["state"] in ("stale", "cancelled"):
                raise HTTPException(409, "来源或授权已变化，请重新检索。")
            if row["state"] in jobs.PENDING:
                continue
            # Check all local sources too, including those not sent to a model.
            import evolution

            weights = evolution.hints(db, actor)
            for source in result["sources"]:
                if (
                    weights.get(source["id"], 1) <= 0
                    or not db.execute(
                        """SELECT 1 FROM notes WHERE
                    project=? AND id=? AND revision=? AND status='active' AND (owner=? OR scope='shared')""",
                        (who[0], source["id"], source["revision"], who[1]),
                    ).fetchone()
                ):
                    raise HTTPException(409, "资料已变更，请重新检索。")
            policy.ensure_allowed(db, who, [result["sources"][i - 1] for i in indices])
            return compose(row, policy.steps(db, who, uid), indices, result)
    queue.transition(uid, "cancelled")
    raise HTTPException(504, "咨询超时，已取消等待。")


def command(queue, actor, payload):
    import adaptation
    import atlas
    import evolution

    op = payload.get("op")
    if type(op) is not str:
        raise ValueError("请指定操作。")
    who = actor["project"], actor["user"]
    providers = queue.providers_for(who)
    read = op in {
        "overview",
        "usage.report",
        "consult",
        "evolution.overview",
        "evolution.impact",
        "graph.snapshot",
        "atlas.tree",
        "atlas.preview",
        "adaptation.overview",
    }
    with queue.store.db(not read) as db:
        if read:
            db.execute("BEGIN")
        if (
            actor["access"] != "studio"
            or not actor["private"]
            or not jobs.authorized(db, who, actor["id"])
        ):
            raise PermissionError("需要本人的私人管理权限。")
        if op == "graph.snapshot":
            if set(payload) != {"op"}:
                raise ValueError("图谱只读取当前空间。")
            # Both projections must refer to the same revisions and privacy rules.
            with local_scan():
                tree = atlas.handle(db, actor, {"op": "atlas.tree"})
                links = evolution.handle(db, actor, {"op": "evolution.overview"}, queue=queue)
            return {
                "nodes": [{k: row[k] for k in ("id", "parent", "name")} for row in tree["nodes"]],
                "items": [
                    {k: row[k] for k in ("id", "node", "revision", "redacted")}
                    for row in tree["items"]
                ],
                "edges": [
                    {k: edge[k] for k in (
                        "source", "source_revision", "target", "target_revision", "kind", "status", "relation"
                    ) if k in edge} for edge in links["edges"]
                ],
            }
        module = {"atlas": atlas, "evolution": evolution, "adaptation": adaptation}.get(
            op.partition(".")[0]
        )
        if module:
            with local_scan():
                result = (module.handle(db, actor, payload, queue=queue) if module is evolution
                          else module.handle(db, actor, payload))
            if not read:
                state.record(db, who, "管家操作", op)
            return result
        if op != "consult":
            fields = {
                "overview": (),
                "usage.report": (),
                "run": (),
                "goal.add": ("text",),
                "goal.finish": ("id",),
                "automation": ("enabled", "cloud"),
                "client.grant": ("id", "enabled"),
            }
            if op not in fields or set(payload) != {"op", *fields[op]}:
                raise ValueError("管家操作或字段无效。")
            if any(type(payload[k]) is not bool for k in ("enabled", "cloud") if k in payload):
                raise ValueError("开关值无效。")
            uid = payload.get("id")
            if "id" in payload and (
                not isinstance(uid, str) or not re.fullmatch("[0-9a-f]{32}", uid)
            ):
                raise ValueError("编号无效。")
            if op == "usage.report":
                return report(db, who)
            if op == "run":
                return state.run(db, actor)
            if op == "automation":
                state.configure(db, who, providers, payload["enabled"], payload["cloud"])
                queue.wake[False].set()
            elif op == "client.grant":
                state.grant(db, who, providers, uid, payload["enabled"])
            elif op == "goal.add":
                text = payload["text"]
                if (
                    not isinstance(text, str)
                    or not 1 <= len(text.strip()) <= 240
                    or tools.sensitive(text)
                ):
                    raise ValueError("请填写不含敏感信息的目标，最多 240 字。")
                db.execute(
                    "INSERT INTO keeper_goals VALUES(?,?,?,?,'open',?)",
                    (new_id(), *who, text.strip(), stamp()),
                )
                state.record(db, who, "目标", "已添加一个待办目标。")
            elif op == "goal.finish":
                if not db.execute(
                    """UPDATE keeper_goals SET state='done' WHERE id=? AND project=? AND owner=?
                    AND state='open'""",
                    (uid, *who),
                ).rowcount:
                    raise ValueError("未找到该待办目标。")
                state.record(db, who, "目标", "已完成一个目标。")
            return overview(db, queue, actor)
    try:
        question = ask_api.ConsultQuestion.model_validate(
            {k: v for k, v in payload.items() if k != "op"}
        )
    except ValidationError:
        raise ValueError("请检查问题内容、范围及深度。") from None
    return consult(queue, actor, question)


def mount(app, queue, actor, admin):
    @app.post("/v1/studio/caretaker")
    def caretaker(payload: dict, c=Depends(admin)):
        try:
            return command(queue, c, payload)
        except (ValidationError, AskError):
            raise HTTPException(422, "管家参数无效。") from None

    @app.post("/v1/consult", response_model=ask_api.LocalAnswer)
    def authorized_consult(p: ask_api.ConsultQuestion, c=Depends(actor)):
        try:
            return consult(queue, c, p)
        except AskError:
            raise HTTPException(422, "无法执行本次咨询。") from None
