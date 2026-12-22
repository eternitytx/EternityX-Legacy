"""Astra chooses tools. Only the host can resolve receipt-local references."""
import json

import agent_cycle
import agent_ledger
import agent_models
import agent_policy
import managed_evidence
import review_budget
import review_journal as journal
import review_planner
import review_tools
import review_sources


def request(message, steps, rounds):
    if len(steps) >= rounds - 1 or (steps and steps[-1]["tool"] == "decide"):
        return message
    return review_planner.build(message, steps, rounds - len(steps) - 1)


def observe(db, who, queue, note, proof, prepared, choice):
    """Replay from currently authorized sources, including during the final pre-write check."""
    import draft_review
    model, message, refs, live = prepared
    data = json.loads(message["text"])
    query = data["claims"][choice["focus"]]
    result = []
    if choice["tool"] == "search_history":
        original = draft_review.current(db, who, proof)
        if not original or original["id"] != note["id"]:
            raise PermissionError
        limit = review_tools.history_limit(db, who)
        rows, mapping = review_tools.search(db, who, queue, original, proof, query, limit=limit)
        capacity = limit - sum(len(c["text"]) for c in data.get("project_records", []))
        data["history"], refs = review_tools.extend(data["history"], refs, rows, mapping, limit=capacity)
        result = [key for key, value in refs.items() if value in mapping.values()]
        message = dict(message, brain_schema=json.loads(json.dumps(message["brain_schema"])))
        message["review_bindings"] = dict(message.get("review_bindings", {}))
        result.extend(review_sources.expand(db, who, queue, original, proof, query, data, message, limit, history_refs=refs.values()))
        props = message["brain_schema"]["properties"]
        props["target"]["enum"] = ["none", *refs]
        for key in data["claims"]:
            props["U_" + key]["enum"] = ["U0", *(t["ref"] for t in data["user_context"])]
    elif choice["tool"] == "inspect_turn":
        result = review_tools.inspect_turn(data["user_context"], query)
    elif choice["tool"] != "decide":
        raise ValueError("无效工具")
    step = dict(choice, result=result)
    data.setdefault("investigation", []).append(step)
    message = dict(message, text=json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return (model, message, refs, live), step


def current(db, who, queue, row, turns, prepared, steps, rounds):
    import private_review
    live = getattr(queue, "refresh_draft_config", lambda: queue)()
    state = private_review.plan(db, who, live, row, turns)
    if isinstance(state, str) or agent_policy.read(db, who).rounds != rounds:
        return False
    for step in steps:
        state, observed = observe(db, who, live, state[3], json.loads(row["proof"]), state,
                                  {k: step[k] for k in ("tool", "focus", "goal")})
        if observed != step:
            return False
    return state == prepared


def investigate(queue, who, row, turns, prepared, rounds):
    import astra_decisions
    from private_review import hold

    job = row["job"]
    steps = []
    while True:
        model, message, refs, note = prepared
        req = request(message, steps, rounds)
        if req is message:
            return prepared, steps
        trace = {}

        def check():
            with queue.store.db() as db:
                db.execute("BEGIN")
                if not current(db, who, queue, row, turns, prepared, steps, rounds):
                    raise PermissionError

        response = astra_decisions._call(model, req, check=check, trace=trace)
        with queue.store.db(True) as db:
            if response is None:
                managed_evidence.release_unsent(db, who, job, "astra")
                hold(db, row, trace.get("hold", "revoked"))
                return None
            item, usage, actual, elapsed = response
            if not db.execute("""SELECT 1 FROM agent_ledger WHERE project=? AND owner=? AND job=?
                    AND provider='astra' AND status='running'""", (*who, job)).fetchone():
                hold(db, row, "interrupted")
                return None
            actual = actual if actual in agent_models.versions(model.model) else ""
            choice = review_planner.parse(item, req) if actual else None
            agent_policy.finish(db, who, job, "astra", "ok" if choice else "error", usage,
                                elapsed, actual, None if choice else trace.get("diagnostic", "invalid"))
            try:
                if not current(db, who, queue, row, turns, prepared, steps, rounds):
                    hold(db, row, "revoked", actual)
                    return None
                if not choice:
                    hold(db, row, trace.get("hold", "invalid" if actual else "unavailable"), actual)
                    return None

                def run(command):
                    return observe(db, who, queue, note, json.loads(row["proof"]), prepared, command)

                prepared, step = agent_cycle.step(req, item, lambda value: review_planner.parse(value, req),
                    dict.fromkeys((*review_planner.TOOLS, "decide"), run), key="tool")
                steps.append(step)
                journal.record_step(db, who, job, len(steps), step, actual,
                                    {**prepared[2], **prepared[1].get("review_bindings", {})})
                review_budget.advance(db, who, job, len(steps), model, request(prepared[1], steps, rounds))
            except agent_ledger.BudgetExceeded:
                hold(db, row, "budget", actual)
                return None
            except (PermissionError, ValueError, KeyError):
                hold(db, row, "revoked", actual)
                return None
