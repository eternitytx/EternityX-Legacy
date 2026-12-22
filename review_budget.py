"""Bound all Astra planning and decision calls to one private review budget."""

import agent_ledger
import agent_models
import agent_policy


def advance(db, who, job, index, model, message):
    """Move a settled planning call aside and reserve the next call atomically.

    The final decision keeps the original key for disposition and replay checks.
    On failure, retain the last charge under its original key.
    """
    if not db.in_transaction or type(index) is not int or not 1 <= index <= 3:
        raise ValueError("审核轮次或事务无效")
    limits = agent_policy.read(db, who)
    if index >= limits.rounds:
        raise agent_ledger.BudgetExceeded
    slots = [f"{job}-plan{i}" for i in range(1, 4)]
    # Dispatch rows are globally keyed. Require an unambiguous owner, a full
    # chronological chain, and no pre-existing later reservations.
    rows = list(db.execute("""SELECT l.job,l.project,l.owner,l.model,l.status,l.total_tokens,
            d.returned_model,d.diagnostic FROM agent_ledger l LEFT JOIN agent_dispatch d
            USING(job,provider) WHERE l.provider='astra' AND l.job IN (?,?,?,?) ORDER BY l.seq""",
            (job, *slots)))
    if ([r[0] for r in rows] != slots[:index-1] + [job]
            or any((r[1], r[2]) != tuple(who) or r[3] != model.model or r[4] != "ok"
                   or r[6] not in agent_models.versions(model.model) or r[7] is not None
                   for r in rows)):
        raise ValueError("审核调用与当前任务不匹配")
    if not limits.unlimited:
        size = agent_models.allowance("astra", model.model, message, model)
        if any(r[5] is None for r in rows) or size + sum(r[5] for r in rows) > limits.task_tokens:
            raise agent_ledger.BudgetExceeded
    db.execute("SAVEPOINT review_advance")
    try:
        target = slots[index-1]
        moved = db.execute("""UPDATE agent_ledger SET job=? WHERE project=? AND owner=?
            AND job=? AND provider='astra' AND status='ok'""", (target, *who, job))
        sent = db.execute("""UPDATE agent_dispatch SET job=? WHERE job=? AND provider='astra'
            AND returned_model=? AND diagnostic IS NULL""", (target, job, rows[-1][6]))
        if moved.rowcount != 1 or sent.rowcount != 1:
            raise ValueError("审核回执已变化")
        agent_policy.admit(db, who, job, "astra", model.model, message, destination=model)
    except BaseException:
        db.execute("ROLLBACK TO review_advance")
        raise
    finally:
        db.execute("RELEASE review_advance")
