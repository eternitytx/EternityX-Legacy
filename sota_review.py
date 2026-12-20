"""Scoped model choice for the full daily review, independent of chat and retrieval.

A profile is installed locally. Only the owner can select it, under a live
daily grant. A lost/rotated binding blocks dispatch instead of falling back.
"""
import draft_review
import astra_decisions
import agent_tools
import keeper_state
import model_roles

SCHEMA = """
CREATE TABLE IF NOT EXISTS sota_review_choice(
 project TEXT NOT NULL, owner TEXT NOT NULL, consent TEXT NOT NULL,
 slot TEXT NOT NULL, binding TEXT NOT NULL, automatic INTEGER NOT NULL CHECK(automatic IN (0,1)),
 PRIMARY KEY(project,owner)
);
CREATE TRIGGER IF NOT EXISTS sota_revoke AFTER DELETE ON astra_daily_access BEGIN
 DELETE FROM sota_review_choice WHERE project=OLD.project AND owner=OLD.owner;
END;
""" + draft_review.SCHEMA + astra_decisions.SCHEMA


def _row(db, who):
    return db.execute("""SELECT c.* FROM sota_review_choice c
        JOIN astra_daily_access a USING(project,owner,consent)
        WHERE c.project=? AND c.owner=?""", who).fetchone()


def auto_enabled(db, who):
    choice = _row(db, who)
    return not choice or bool(choice["automatic"])


def profiles(queue, who):
    original = queue.providers_for(who).get("astra")
    if not original or original.model != agent_tools.ASTRA:
        return {}
    return model_roles.catalog(queue,who)


def settings(db, who, queue):
    import daily_full
    choice = _row(db, who)
    models = profiles(queue, who)
    role = model_roles._row(db,who,"astra")
    slot = choice["slot"] if choice else role["slot"] if role else "astra"
    valid = slot in models and (not choice or choice["binding"] == keeper_state.binding({slot:models[slot]}))
    if role:
        valid = (valid and slot==role["slot"] and model_roles.binding(queue,who,"astra",slot)==role["binding"]
                 and (not daily_full.access(db,who,queue) or model_roles.permitted(db,queue,who,"astra",slot)))
    instant = db.execute("""SELECT 1 FROM instant_link_access JOIN astra_daily_access
                          USING(project,owner,consent) WHERE project=? AND owner=?""",who).fetchone()
    return dict(delegated=astra_decisions.enabled(db,who),slot=slot, valid=valid, instant=bool(instant), drafts=bool(draft_review.token(db,who)), automatic=not choice or bool(choice["automatic"]),
                available=bool(daily_full.access(db, who, queue)),
                options=[dict(slot=k, **m.describe()) for k,m in models.items()])


def select(db, who, queue, slot, automatic):
    import daily_full
    consent = daily_full.access(db, who, queue)
    models = profiles(queue, who)
    if not consent or slot not in models or type(automatic) is not bool:
        raise ValueError("请核对每日全库整理授权和强模型配置。")
    if db.execute("""SELECT 1 FROM managed_tasks WHERE project=? AND owner=?
            AND route IN ('daily_full','daily_map','instant_map') AND state IN ('queued','running') LIMIT 1""",who).fetchone():
        raise ValueError("本轮审核尚未结束，请完成后再切换。")
    model = models[slot]
    db.execute("INSERT OR REPLACE INTO sota_review_choice VALUES(?,?,?,?,?,?)",
               (*who, consent, slot, keeper_state.binding({slot:model}), int(automatic)))
    return model.model


def selected(db, who, queue):
    choice = _row(db, who)
    role = model_roles._row(db,who,"astra")
    slot = choice["slot"] if choice else role["slot"] if role else "astra"
    model = profiles(queue, who).get(slot)
    if role and (role["slot"]!=slot or model_roles.selected(db,who,queue,"astra")!=model):
        raise agent_tools.Obsolete
    if not model:
        raise agent_tools.Obsolete
    binding = keeper_state.binding({slot:model})
    if choice and binding != choice["binding"]:
        raise agent_tools.Obsolete
    # A missing field on historical pages always denotes the original Astra.
    tag = {} if slot == "astra" else dict(slot=slot, model=model.model, binding=binding)
    return model, tag
