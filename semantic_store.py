"""Owner-only review of disposable relationships. No original text or model prose."""
from collections import Counter
import json
import time

import agent_tools
import astra_daily
import daily_full
import automation_policy as policy
import learn_store
from memory import digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS astra_semantic_jobs(
 job TEXT PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
 signature TEXT NOT NULL, lane TEXT NOT NULL, schedule TEXT NOT NULL,
 state TEXT NOT NULL, choice TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '',
 created INTEGER NOT NULL, updated INTEGER NOT NULL, due INTEGER NOT NULL,
 UNIQUE(project,owner,signature)
);
CREATE TABLE IF NOT EXISTS astra_semantic_reviews(
 seq INTEGER PRIMARY KEY, project TEXT NOT NULL, owner TEXT NOT NULL, generation INTEGER NOT NULL,
 signature TEXT NOT NULL, action TEXT NOT NULL, relation TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS astra_semantic_scope ON astra_semantic_reviews(project,owner,generation,signature,seq);
CREATE TRIGGER IF NOT EXISTS astra_semantic_departed AFTER DELETE ON members BEGIN
 DELETE FROM astra_semantic_reviews WHERE project=OLD.project AND owner=OLD.user;
 DELETE FROM astra_semantic_jobs WHERE project=OLD.project AND owner=OLD.user;
END;
"""


def recover(db):
    db.execute("""UPDATE astra_semantic_jobs SET state='failed',reason='interrupted',updated=?
        WHERE state='running'""", (int(time.time()),))


def jobs(db, who, signatures):
    if not signatures:
        return {}
    return {row["signature"]:row for row in db.execute("""SELECT s.*,l.status,l.total_tokens,l.model,
        d.returned_model,d.diagnostic FROM astra_semantic_jobs s
        LEFT JOIN agent_ledger l ON l.job=s.job AND l.project=s.project AND l.owner=s.owner AND l.provider='astra'
        LEFT JOIN agent_dispatch d ON d.job=l.job AND d.provider=l.provider
        WHERE s.project=? AND s.owner=? AND s.signature IN (SELECT value FROM json_each(?))""",
        (*who, json.dumps(list(signatures))))}


def votes(db, who, generation):
    return {r["signature"]:r for r in db.execute("""SELECT * FROM astra_semantic_reviews
        WHERE project=? AND owner=? AND generation=? ORDER BY seq""", (*who,generation))}


def _verdict(job, gen, options):
    if not job:
        return "waiting", ""
    if job["generation"] != gen:
        return "stale", ""
    if job["state"] != "done":
        return job["state"], ""
    if (job["status"] != "ok" or job["model"] != agent_tools.ASTRA or job["diagnostic"]
            or job["returned_model"] != agent_tools.ASTRA
            or job["choice"] not in ("none", *options)):
        return "stale", ""
    return "done", job["choice"]


def view(db, who, queue, result):
    """The caller obtains result through the current, fully rechecked index."""
    gen = policy.generation(db, who)
    proposals = result.get("proposals", {})
    decisions = votes(db, who, gen)
    receipts = jobs(db, who, proposals)
    active = astra_daily.active(db, who, queue)
    consolidated = bool(daily_full.access(db,who,queue))
    items, counts = [], Counter()
    by_lane = {}
    used, unknown = 0, 0
    for key, row in proposals.items():
        job = receipts.get(key)
        check, suggestion = _verdict(job, gen, row["choices"])
        vote = decisions.get(key)
        if job and job["generation"] == gen:
            if job["total_tokens"] is not None:
                used += job["total_tokens"]
            elif job["status"] and job["status"] != "running":
                unknown += 1
        if (consolidated or not active or not row["plannable"] or vote) and check in ("waiting","queued"):
            check = "local"
        counts[check] += 1
        summary = by_lane.setdefault(row["lane"],Counter())
        summary["compared"] += 1
        summary[check] += 1
        if suggestion == "none":
            counts["abstained"] += 1
            summary["abstained"] += 1
        relation = suggestion if suggestion and suggestion != "none" else row["local"]
        if not relation:
            continue
        state = "pending"
        if vote and vote["relation"] == relation:
            state = {"accept":"accepted","reject":"rejected","undo":"undone"}[vote["action"]]
        guard = digest(json.dumps([key,gen,check,suggestion,relation,vote["seq"] if vote else 0]))
        items.append(dict(key=key, guard=guard, lane=row["lane"], relation=relation, status=state,
                          branch=row["branch"], refs=row["refs"], directed=row["directed"],
                          clues=row["clues"], topic=row["topic"], attribute=row["attribute"],
                          subject=row["subject"], similarity=row["similarity"], model=check,
                          verdict=suggestion, reviewed=vote["created"] if vote else None,
                          reason=job["reason"] if job else "", tokens=job["total_tokens"] if job else None))
        counts[row["lane"]] += 1
        counts[state] += 1
        summary[state] += 1
    items.sort(key=lambda x: (x["status"] != "accepted", x["status"] != "pending", x["lane"], x["key"]))
    return dict(generation=gen, active=active, items=items, counts=dict(counts),
                by_lane={k:dict(v) for k,v in by_lane.items()}, proposed=len(proposals),
                tokens=used, unknown=unknown)


def review(db, who, queue, cmd):
    """A vote changes one private, reversible association. It is never a fact edit."""
    import astra_knowledge
    result = astra_knowledge.current(db, who, queue)
    if not result or result.get("building"):
        raise learn_store.Stale("证据正在更新，请刷新后再核对。")
    data = view(db, who, queue, result)
    item = next((x for x in data["items"] if x["key"] == cmd.key and x["guard"] == cmd.guard), None)
    if not item or data["generation"] != cmd.generation:
        raise learn_store.Stale("依据、策略或审核状态已经改变。")
    decided = item["status"] in ("accepted", "rejected")
    if decided != (cmd.action == "undo"):
        raise learn_store.Stale("这条关系的核对状态已变化。")
    if item["lane"] == "project" and cmd.action == "accept" and any(
            x["status"] == "accepted" and x["lane"] == "project"
            and x["refs"][0]["id"] == item["refs"][0]["id"] for x in data["items"]):
        raise learn_store.Stale("该条线索已关联另一份档案。请先撤销原来的选择。")
    db.execute("""INSERT INTO astra_semantic_reviews
        (project,owner,generation,signature,action,relation,created) VALUES(?,?,?,?,?,?,?)""",
        (*who, cmd.generation, cmd.key, cmd.action, item["relation"], int(time.time())))
    return view(db, who, queue, result)


def lookup(db, who, queue, result, path, branch):
    """Only owner-endorsed cross-project links expand an explicit lookup.

    Fact history is separate. Return only original, already client-readable
    revisions. Neither model verdicts nor derived claims become query hits.
    """
    entries = result.get("entries", {})
    out = set()
    def visible(ref):
        item = entries.get(ref["id"]) or result.get("learned", {}).get(ref["id"])
        return (item and item.get("lookup") and item["branch"] == branch
                and item["revision"] == ref["revision"])

    if len(path) == 2 and path[0] in ("项目关联","项目档案"):
        for edge in view(db, who, queue, result)["items"]:
            if edge["status"] != "accepted" or edge["branch"] != branch:
                continue
            a,b = edge["refs"]
            if not visible(a) or not visible(b):
                continue
            if edge["lane"] == "cross" and path[0] == "项目关联":
                if path[1] in (a["project"].casefold(),b["project"].casefold()):
                    out.update((a["id"],b["id"]))
            elif edge["lane"] == "project" and path == ("项目档案",edge["topic"].casefold()):
                out.update((a["id"], b["id"]))
    if path[0] == "事实演化" and len(path) in (2,3):
        for chain in result.get("evolution",{}).get("facts",[]):
            if (chain["branch"] != branch or chain["subject"].casefold() != path[1]
                    or len(path) == 3 and chain["attribute"].casefold() != path[2]):
                continue
            refs = chain["refs"]
            if all(visible(ref) for ref in refs):
                out.update(ref["id"] for ref in refs)
    return out
