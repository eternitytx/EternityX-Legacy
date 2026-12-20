"""Reconstruct only the exact snippets previously served to a still-authorized reader."""

import json
import time

import agent_tools
import automatic
import evolution
from file_guard import local_scan
from memory import digest
from ranking import excerpt_at
import review


READ_ONLY_POLICY = "automatic-v1"
POLICY = "automatic-v2"


def _signature(call_id, index, grant, hit, excerpt):
    # Bind each range to its original credential, position and revision. A
    # changed scope or same-revision replacement must never expose new text.
    return digest(json.dumps([
        call_id, index, grant, hit["id"], hit["revision"], hit["owner"], hit["scope"],
        hit["title"], hit["client"], hit["kind"], hit["updated"], excerpt,
    ], ensure_ascii=False, sort_keys=True))


def _clients(db, actor, uid=None):
    where = " AND c.id=?" if uid is not None else ""
    args = (actor["project"], actor["user"], time.time())
    return {row["id"]: dict(row) for row in db.execute("""
        SELECT c.id,c.client,c.access,c.private,c.auto,c.expires,
               EXISTS(SELECT 1 FROM network_grants WHERE client_id=c.id) AS network
        FROM clients c JOIN members m ON m.project=c.project AND m.user=c.user
        WHERE c.project=? AND c.user=? AND (c.expires=0 OR c.expires>?)
          AND ((c.access='read' AND c.auto=0) OR (c.access='write' AND c.private=1))
    """ + where, (*args, uid) if where else args)}


def _binding(client):
    # Never persist the client secret or its authentication hash. The grant
    # ID is stable until revoked and a replacement receives a new random ID.
    return {k: client[k] for k in ("id", "access", "private", "network", "auto", "expires")}


def capture(call_id, reader, hits, gate):
    """The rows, slices and audit are all from the same search transaction."""
    current = _clients(gate.db, reader, reader["id"]).get(reader["id"])
    # Authorization may have changed during embedding. Recheck before the
    # context and its receipt leave the same write transaction.
    if not current or current["client"] != reader["client"]:
        raise PermissionError("客户端凭证已失效或权限已变化，请重新授权。")
    grant = _binding(current)
    if any(reader.get(key) != value for key, value in grant.items()):
        raise PermissionError("客户端凭证已失效或权限已变化，请重新授权。")
    meta = dict(policy=POLICY, grant=grant, budget=automatic.EXCERPT_LIMIT, parts=[
        [*gate.bounds[hit["id"]], _signature(call_id, index, grant, hit, hit["excerpt"])]
        for index, hit in enumerate(hits)
    ])
    if gate.topic:
        if getattr(gate, "alias_ref", None):
            meta["alias_ref"] = list(gate.alias_ref)
        # Keep exclusion checks specific to project continuations. No topic name,
        # branch text or derived conclusion is written into the audit.
        meta["project_refs"] = [hit["id"] for hit in hits if gate.priority[hit["id"]][1] == "project"]
        bindings = [[hit["id"], hit["revision"], gate.project_bindings[hit["id"]]]
                    for hit in hits if hit["id"] in gate.project_bindings]
        if bindings:
            meta["project_bindings"] = bindings
    return meta


class Visibility:
    """One snapshot for history rows. Never substitute a similarly named client."""

    def __init__(self, db, actor):
        who = actor["project"], actor["user"]
        self.db, self.actor = db, actor
        self.accepted = None
        self.clients = _clients(db, actor)
        self.owner = actor["user"]
        self.rejected = {r[0] for r in db.execute("""
            SELECT note FROM discovery_index WHERE project=? AND owner=? AND decision='reject'
        """, who)}
        self.hidden = {uid for uid, weight in evolution.hints(db, actor).items() if weight <= 0}
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_private'").fetchone():
            self.hidden.update(row[0] for row in db.execute("""
                SELECT p.note FROM agent_private p JOIN notes n ON n.id=p.note AND n.owner=p.owner
                WHERE p.project=? AND n.project=p.project AND (n.owner=? OR n.scope='shared')
            """, who))
        self.hidden.update(automatic.projection_exclusions(db, actor))
        unresolved = set()
        for a, b in db.execute("""
            SELECT e.source,e.target FROM evolution_edges e
             JOIN notes a ON a.id=e.source AND a.revision=e.source_revision
             JOIN notes b ON b.id=e.target AND b.revision=e.target_revision
            WHERE e.project=? AND e.owner=? AND e.kind='conflict'
              AND a.project=e.project AND a.owner=e.owner AND a.status='active'
              AND b.project=e.project AND b.owner=e.owner AND b.status='active'
        """, who):
            if a not in self.hidden and b not in self.hidden:
                unresolved.update((a, b))
        self.hidden.update(unresolved)

    def original(self, label, meta):
        if not isinstance(meta, dict):
            return None
        if "alias_ref" in meta:
            import project_alias

            if not project_alias.live(self.db, self.actor, meta["alias_ref"]):
                return None
        refs = meta.get("project_refs", [])
        if not isinstance(refs, list) or any(not isinstance(uid, str) or uid in self.rejected for uid in refs):
            return None
        bindings = meta.get("project_bindings")
        if bindings is not None:
            import project_discovery

            if self.accepted is None:
                # Only explicit decisions are checked here. No vector ranking
                # or new read receipt is needed to verify their evidence.
                self.accepted = {(l["id"], l["revision"]): l["binding"]
                                 for g in project_discovery.groups(self.db, self.actor, None)
                                 for l in g["links"] if l["state"] == "accept" and l["binding"]}
            if not isinstance(bindings, list) or any(
                    not isinstance(b, list) or len(b) != 3 or not isinstance(b[0], str)
                    or type(b[1]) is not int or not isinstance(b[2], str)
                    or self.accepted.get((b[0], b[1])) != b[2] for b in bindings):
                return None
        grant = meta.get("grant")
        if meta.get("policy") == READ_ONLY_POLICY and isinstance(grant, list) and len(grant) == 3:
            # Legacy receipts were only issued to readers. A credential whose
            # access has since changed must not inherit their history.
            client = self.clients.get(grant[0]) if isinstance(grant[0], str) else None
            if (not client or client["access"] != "read"
                    or grant != [client["id"], client["private"], client["network"]]):
                return None
        elif meta.get("policy") == POLICY and isinstance(grant, dict) and isinstance(grant.get("id"), str):
            client = self.clients.get(grant["id"])
            if not client or grant != _binding(client):
                return None
        else:
            return None
        return client if client["client"] == label else None

    def allowed(self, client, row):
        return (row["status"] == "active" and row["id"] not in self.hidden
                and (row["scope"] == "shared" or (client["private"] and row["owner"] == self.owner)))


def _facts(row):
    rec = row["record"]
    group, stage = agent_tools.group(rec), rec.get("stage", "unknown")
    yield ("title", group, stage, row["title"]), review.normalized(row["body"])
    for pair, value in evolution._claims(dict(body=row["body"], kind=row["kind"], stage=stage)):
        yield ("claim", group, stage, *pair), value


def _available(db, store, actor, visible, client, refs):
    """Read in the original audience, checking competing active claims even before a scan."""
    # Always use the read predicate, even when the original client could write.
    reader = dict(actor, access="read", private=client["private"])
    where, args = store.permission(reader)

    def matching(predicate, values):
        sql = """SELECT n.id,n.owner,n.scope,n.revision,n.status,n.kind,n.title,n.body,n.client,
                        n.updated,p.payload FROM notes n LEFT JOIN project_records p
                        ON p.note=n.id AND p.revision=n.revision WHERE """ + where + " AND " + predicate
        for item in db.execute(sql, (*args, *values)):
            if visible.allowed(client, item):
                yield dict(item, record=json.loads(item["payload"] or "{}"))

    notes = {row["id"]: row for row in matching(
        "n.id IN (SELECT json_extract(value,'$.id') FROM json_each(?))", [json.dumps(refs)]
    ) if automatic.may_inject(row, row["record"])}
    if not notes:
        return {}
    keys = {}
    for uid, row in notes.items():
        for key, value in _facts(row):
            keys.setdefault(key, []).append((uid, value))
    titles = json.dumps([row["title"] for row in notes.values()])
    claims = any(key[0] == "claim" for key in keys)
    for other in matching(
        "(n.title IN (SELECT value FROM json_each(?)) OR (? AND n.kind IN ('fact','decision','preference')))",
        [titles, claims],
    ):
        if (other["record"].get("stage") == "proposed"
                or automatic._TENTATIVE.search(other["title"] + "\n" + other["body"])
                or not automatic.may_inject(other, other["record"])):
            continue
        for key, value in _facts(other):
            for uid, previous in keys.get(key, ()):
                if previous != value:
                    notes.pop(uid, None)
        if not notes:
            break
    return notes


def last_project(db, actor):
    """A short follow-up may refer only to the immediately preceding served project.

    No query text, device heuristic or new persistent session state. A different
    request, changed grant, revision or stale excerpt breaks the reference.
    """
    if not actor["private"]:
        return None
    call = db.execute("""
        SELECT c.id,c.client,c.hits,t.statistics FROM calls c
        LEFT JOIN retrieval_traces t ON t.call_id=c.id
        WHERE c.project=? AND c.user=? AND julianday(c.at) BETWEEN julianday('now','-30 minutes')
          AND julianday('now','+1 second')
        ORDER BY c.at DESC,c.rowid DESC LIMIT 1
    """, (actor["project"], actor["user"])).fetchone()
    if not call:
        return None
    trace = json.loads(call["statistics"] or "{}")
    meta = trace.get("preview")
    position = trace.get("anchor_position")
    if not trace.get("automatic") or type(position) is not int or not 1 <= position <= 20:
        return None
    visibility = Visibility(db, actor)
    reader = visibility.original(call["client"], meta)
    if not reader or not reader["private"]:
        return None
    refs, parts = json.loads(call["hits"]), meta.get("parts")
    if (not isinstance(parts, list) or not isinstance(refs, list) or len(refs) != len(parts)
            or not position <= len(refs) == trace.get("returned")):
        return None
    ref, part = refs[position - 1], parts[position - 1]
    if not isinstance(ref, dict) or not isinstance(part, list) or len(part) != 3:
        return None
    row = db.execute("""SELECT * FROM notes WHERE project=? AND owner=? AND id=? AND revision=?
                        AND status='active' AND scope='private'""",
                     (actor["project"], actor["user"], ref.get("id"), ref.get("revision"))).fetchone()
    if not row or not visibility.allowed(reader, row) or row["id"] not in meta.get("project_refs", []):
        return None
    if trace.get("branch_scoped"):
        # A project-wide decision may be the only quote that fit. It cannot
        # identify which checkout was used or authorize an unbranched release.
        import project_evidence

        record = agent_tools.record_for(db, row)
        if not (record["branch"] if record else project_evidence.branch_of(row)):
            return None
    start, end, signature = part
    if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(row["body"])
            or end - start > automatic.EXCERPT_LIMIT):
        return None
    excerpt = excerpt_at(row["body"], start, end)
    if _signature(call["id"], position - 1, meta["grant"], row, excerpt) != signature:
        return None
    return row


def preview(store, actor, call_id):
    from agent_queue import authorized

    if actor["access"] != "studio" or not actor["private"]:
        raise PermissionError("请登录本人私人空间。")
    who = actor["project"], actor["user"]
    with store.db() as db, local_scan():
        db.execute("BEGIN")
        if not authorized(db, who, actor["id"]):
            raise PermissionError("私人会话已失效。")
        call = db.execute("""
            SELECT c.client,c.hits,t.statistics FROM calls c
            LEFT JOIN retrieval_traces t ON t.call_id=c.id
            WHERE c.project=? AND c.user=? AND c.id=?
        """, (*who, call_id)).fetchone()
        if not call:
            raise LookupError
        trace = json.loads(call["statistics"] or "{}")
        meta = trace.get("preview")
        if not trace.get("automatic") or meta is None:
            return dict(status="unrecorded", items=[])
        visible = Visibility(db, actor)
        unavailable = dict(status="unavailable", items=[])
        client = visible.original(call["client"], meta)
        if not client:
            return unavailable
        refs = json.loads(call["hits"])
        parts = meta.get("parts")
        limit = trace.get("limit")
        if (not isinstance(parts, list) or type(limit) is not int or not 1 <= limit <= 20
                or meta.get("budget") != automatic.EXCERPT_LIMIT or not isinstance(refs, list)
                or len(refs) != len(parts) or len(refs) != trace.get("returned") or len(refs) > limit):
            return unavailable
        items = []
        result = dict(policy=meta["policy"], client_suffix=client["id"][-6:], client_access=client["access"],
                      budget=meta["budget"], limit=limit, returned=len(refs), items=items)
        # A served context is not a host receipt. Keep pre-2.0 measurements unknown.
        result.update(host_injection="unknown", model_use="unknown")
        for field in ("context_chars", "context_bytes", "estimated_tokens", "char_limit", "token_estimate_limit"):
            if type(trace.get(field)) is int and trace[field] >= 0:
                result[field] = trace[field]
        if not refs:
            return dict(result, status="empty")
        if any(not isinstance(ref, dict) or not isinstance(ref.get("id"), str)
               or not isinstance(part, list) or len(part) != 3 for ref, part in zip(refs, parts)):
            return unavailable
        notes = _available(db, store, actor, visible, client, refs)
        for index, (ref, part) in enumerate(zip(refs, parts)):
            row = notes.get(ref["id"])
            if not row or row["revision"] != ref.get("revision"):
                continue
            start, end, fingerprint = part
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(row["body"])
                    or end - start > meta["budget"]):
                continue
            excerpt = excerpt_at(row["body"], start, end)
            if len(excerpt) > meta["budget"] or _signature(call_id, index, meta["grant"], row, excerpt) != fingerprint:
                continue
            items.append(dict(position=index + 1, title=row["title"], content=excerpt,
                              revision=row["revision"], source=row["client"]))
        return dict(result, status="complete" if len(items) == len(refs) else "partial")
