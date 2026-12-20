"""Local operator's revision-locked review of already migrated owner history.

Separate from auto-learning, recall eligibility, project briefs and sharing.
This is not a new provider grant or a source of facts. Only a document job
with a frozen request can dispatch, and each review contains a single note.
"""
import hashlib
import json
import re

import agent_tools
import automation_existing as existing
import automation_policy as policy
import catalog_source
import history_redaction
import managed_evidence
import memory_events


PREFIX = "owner3."
SCHEMA = """
CREATE TABLE IF NOT EXISTS astra_owner_requests(
 job TEXT PRIMARY KEY REFERENCES astra_full_jobs(job) ON DELETE CASCADE,
 request TEXT NOT NULL, issued TEXT NOT NULL, signature TEXT NOT NULL,
 purpose TEXT NOT NULL CHECK(purpose IN ('review','reissue')),
 dispatch TEXT NOT NULL UNIQUE, prior_reason TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS astra_owner_followups(
 job TEXT NOT NULL REFERENCES astra_owner_requests(job) ON DELETE CASCADE,
 prior TEXT NOT NULL UNIQUE, dispatch TEXT NOT NULL UNIQUE, reason TEXT NOT NULL,
 request TEXT NOT NULL, issued TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS astra_followups_job ON astra_owner_followups(job);
CREATE TRIGGER IF NOT EXISTS astra_followups_forget AFTER DELETE ON astra_owner_requests BEGIN
 DELETE FROM astra_owner_followups WHERE job=OLD.job;
END;
CREATE TRIGGER IF NOT EXISTS astra_followup_withdraw AFTER DELETE ON astra_owner_followups BEGIN
 UPDATE astra_full_jobs SET state='stale',reason='scope',result='[]' WHERE job=OLD.job;
END;
CREATE TRIGGER IF NOT EXISTS astra_owner_withdraw AFTER DELETE ON astra_owner_requests BEGIN
 UPDATE astra_full_jobs SET state='stale',reason='scope',result='[]' WHERE job=OLD.job;
END;
CREATE TRIGGER IF NOT EXISTS astra_owner_forget AFTER DELETE ON astra_full_jobs BEGIN
 DELETE FROM astra_owner_requests WHERE job=OLD.job;
END;
CREATE TRIGGER IF NOT EXISTS astra_owner_private AFTER INSERT ON agent_private BEGIN
 UPDATE astra_full_jobs SET state='stale',reason='scope',result='[]'
 WHERE project=NEW.project AND owner=NEW.owner AND job IN (SELECT job FROM astra_owner_requests)
 AND EXISTS(SELECT 1 FROM json_each(refs) WHERE json_extract(value,'$[0]')=NEW.note);
END;
"""


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
                                     sort_keys=True).encode()).hexdigest()


def _reconciled(db, who, note):
    """An explicitly reconciled migration pair, never an ordinary edited v2.

    Verify both receipts, immutable source links and exact revision records.
    Only the selected current body is eligible. The prior body never goes
    into the model material. No automatic grant is created or repaired.
    """
    uid = note["id"]
    if (note["revision"] != 2 or note["idem"] is not None or note["related"] != "[]"
            or db.execute("SELECT 1 FROM memory_events WHERE note=? AND source<>'historical'", (uid,)).fetchone()):
        return None
    sources = db.execute("""SELECT * FROM sources WHERE note_id=? AND lane IN ('memory','prior')
        ORDER BY lane""", (uid,)).fetchall()
    versions = db.execute("SELECT * FROM revisions WHERE note=? ORDER BY revision", (uid,)).fetchall()
    if len(sources) != 2 or len(versions) != 2:
        return None
    current, prior = sources
    if (current["lane"] != "memory" or prior["lane"] != "prior" or current["canonical"] or current["body"]
            or prior["canonical"] != current["id"] or current["key_id"] != prior["key_id"]
            or len(current["key_id"]) < 16 or not note["origin"].endswith(current["key_id"][:16])
            or current["source_hash"] == prior["source_hash"]
            or json.loads(current["flags"]) != ["已核对新旧两个版本"]
            or json.loads(prior["flags"]) != ["已有核对后的新版，仅保留旧版"]
            or current["title"] != note["title"] or current["modified"] != note["updated"]
            or prior["modified"] != note["created"]):
        return None
    for rev, (s, v) in enumerate(zip((prior, current), versions), 1):
        obj = json.loads(v["record"])
        if ((s["project"], s["owner"]) != who or s["scope"] != "private"
                or not re.fullmatch("[0-9a-f]{64}", s["source_hash"])
                or v["actor"] != note["client"] or v["revision"] != rev
                or any(obj.get(k) != note[k] for k in ("id", "owner", "project", "scope", "status", "client"))
                or obj.get("revision") != rev or obj.get("title") != s["title"]
                or (rev == 1 and obj.get("body") != s["body"]) or (rev == 2 and obj != note)):
            return None
    return digest([list(map(tuple, sources)), list(map(tuple, versions))])


def _context(db, who, queue, note, event, hints):
    uid, revision = note["id"], note["revision"]
    ref = (*who, uid, revision)
    config = policy.record(db, who)
    if not config or not policy.allows(db, who, "global_cloud", provider="astra"):
        return None
    binding = policy.bindings(queue, who, ["astra"]).get("astra")
    if not binding or binding != json.loads(config["providers"]).get("astra"):
        return None
    if (event["action"] != "historical" or event["source"] != "historical"
            or event["client"] or event["source_event"] or event["previous_revision"] != revision-1
            or agent_tools.record_for(db, note) is not None):
        return None
    if db.execute("""SELECT 1 FROM agent_private WHERE project=? AND owner=? AND note=?
        UNION ALL SELECT 1 FROM catalog_exclusions WHERE project=? AND owner=? AND note=? AND revision=?
        UNION ALL SELECT 1 FROM discovery_index WHERE project=? AND owner=? AND note=? AND decision='reject'
        UNION ALL SELECT 1 FROM managed_refs r JOIN managed_tasks t ON t.job=r.job
          WHERE t.project=? AND t.owner=? AND r.note=? AND r.revision=? AND t.state IN ('rejected','undone')
        UNION ALL SELECT 1 FROM atlas_entries e JOIN json_each(e.path) p JOIN atlas_labels l
          ON l.project=e.project AND l.owner=e.owner AND l.node=json_extract(p.value,'$[0]')
          WHERE e.project=? AND e.owner=? AND e.note=? AND e.revision=? AND l.locked=1 LIMIT 1""",
                  (*ref[:3], *ref, *ref[:3], *ref, *ref)).fetchone():
        return None
    if revision == 1:
        if not catalog_source.eligible(db, who, event):
            return None
        receipt = existing.verified(db, who, uid).get(uid)
    else:
        receipt = _reconciled(db, who, note)
    if not receipt:
        return None
    # One-time read of past material does not make it current again. A manual
    # hold, explicit removal or other unresolved exclusion remains binding.
    row = db.execute("""SELECT policy FROM evolution_life WHERE project=? AND owner=?
                      AND note=? AND revision=?""", ref).fetchone()
    life = json.loads(row[0]) if row else {}
    if life.get("manual") or life.get("hold"):
        return None
    state = "expired" if life.get("state") == "expired" else "core" if life.get("layer") == "L0" else "history"
    if hints.get(uid, 1) <= 0 and state == "history":
        return None
    route = []
    if managed_evidence.has_brief(db, who, note):
        # A project exception can never be redirected to another model. With
        # multiple possible matches require every candidate to allow Astra.
        for rule in db.execute("SELECT * FROM project_briefs WHERE project=? AND owner=? ORDER BY topic", who):
            if rule["state"] == "off" or rule["provider"] != "astra" or rule["binding"] != binding:
                return None
            route.append((rule["topic"], rule["provider"], rule["binding"]))
        if not route:
            return None
    return dict(source=digest([who, config["generation"], binding, receipt, state, route]),
                lifecycle=state, project_route=bool(route), reconciled=revision == 2)


def read(db, who, queue, ref, hints):
    event = memory_events.lookup(db, who, *ref)
    if not event:
        return None, "scope"
    note = memory_events.read(db, who, event)
    if not note:
        return None, "scope"
    context = _context(db, who, queue, note, event, hints)
    if not context:
        return None, "scope"
    material, reason = history_redaction.material(note)
    if not material:
        return None, reason
    material.update(context)
    return material, ""
