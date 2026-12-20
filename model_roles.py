"""Per-space managed text roles. Keep original authorizations and receipts intact."""
import json

import agent_config
import agent_tools
import automation_policy as policy
import keeper_state


def catalog(queue, who):
    builtins = queue.providers_for(who)
    models = {k:m for k,m in builtins.items() if k in ("flash","astra") and m.key_path
              and agent_config._route(k)==(m.url,m.model)}
    if models:
        for key,m in getattr(queue,"review_models",{}).items():
            if agent_config.review_route(key)==(m.url,m.model) and m.key_path:
                models[key] = m
        import model_gateway
        models.update(model_gateway.catalog(queue,who))
    return models


def binding(queue,who,role,slot):
    models = catalog(queue,who)
    if role in models and slot in models:
        return keeper_state.binding({role:models[role],slot:models[slot]})


def _row(db,who,role):
    return db.execute("SELECT * FROM managed_model_choices WHERE project=? AND owner=? AND role=?",
                      (*who,role)).fetchone()


def authorized(db,queue,who,role):
    return (policy.allows(db,who,"global_cloud",provider=role) and
            policy.bindings(queue,who,[role]).get(role) ==
            json.loads(policy.record(db,who)["providers"])[role] and role in catalog(queue,who))


def permitted(db,queue,who,role,slot):
    return authorized(db,queue,who,role) and (
        slot not in ("flash","astra") or role==slot or authorized(db,queue,who,slot))


def settings(db,queue,who):
    models = catalog(queue,who)
    result = {}
    for role in ("flash","astra"):
        row = _row(db,who,role)
        slot = row["slot"] if row else role
        valid = bool(role in models and slot in models and
                     (not row or row["binding"]==binding(queue,who,role,slot)))
        available = authorized(db,queue,who,role)
        if available and row and not permitted(db,queue,who,role,slot):
            valid = False
        result[role] = dict(slot=slot,valid=valid,available=available,
                            options=[dict(slot=k,**m.describe()) for k,m in models.items()
                                     if k==role or permitted(db,queue,who,role,k)])
    return result


def selected(db,who,queue,role):
    """Called only after the original source/feature grants have passed."""
    row = _row(db,who,role)
    if not row:
        return queue.providers_for(who).get(role)
    slot = row["slot"]
    if not permitted(db,queue,who,role,slot) or binding(queue,who,role,slot)!=row["binding"]:
        raise agent_tools.Obsolete
    return catalog(queue,who)[slot]


def choose(db,who,queue,role,slot):
    import daily_full
    import sota_review
    key = binding(queue,who,role,slot)
    if not key or not permitted(db,queue,who,role,slot):
        raise ValueError("请核对当前空间的模型授权和服务端配置。")
    if db.execute("""SELECT 1 FROM managed_tasks WHERE project=? AND owner=? AND provider=?
        AND state IN ('queued','running') UNION ALL
        SELECT 1 FROM agent_ledger WHERE project=? AND owner=? AND provider=? AND status='running'
        LIMIT 1""", (*who,role,*who,role)).fetchone():
        raise ValueError("该角色还有任务未完成，请稍后再切换。")
    if role=="astra":
        # Keep existing daily-only choices and consent separate until the
        # owner explicitly selects a replacement for the entire text role.
        access = db.execute("SELECT 1 FROM astra_daily_access WHERE project=? AND owner=?",who).fetchone()
        if access:
            if not daily_full.access(db,who,queue):
                raise ValueError("请先恢复每日审核授权，再切换 SOTA。")
            sota_review.select(db,who,queue,slot,sota_review.auto_enabled(db,who))
    db.execute("INSERT OR REPLACE INTO managed_model_choices VALUES(?,?,?,?,?)",(*who,role,slot,key))
    return catalog(queue,who)[slot].model
