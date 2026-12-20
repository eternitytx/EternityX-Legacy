"""All-or-nothing source validation inside the caller's local_scan and DB snapshot."""
from itertools import combinations
import json
import re
import sqlite3

import brain_filing
import agent_routing
import agent_tools as tools
from assist import Assistant
import automation_policy as policy
import curator_source
import evolution
import managed_evidence as evidence
import managed_learning
import memory_events
import history_index
import project_links


def _read_grant(db, who, provider, event):
    # curator_source already validated the exact historical grant or paired
    # learning receipt. Studio and ordinary API writes are not cloud grants.
    if event["source"] == "historical":
        return True
    return (event["source"] == "learning" and bool(event["client"])
            and policy.allows(db, who, "global_cloud", provider=provider, client=event["client"])
            and memory_events.source_live(db, who, event))


def _load(db, who, queue, refs, provider):
    if not policy.allows(db, who, "global_cloud", provider=provider):
        return []
    mode = policy.record(db, who)
    binding = json.loads(mode["providers"]).get(provider)
    if not isinstance(binding, str) or not re.fullmatch("[0-9a-f]{64}", binding):
        return []

    cards, notes = [], []
    hints = evidence.weights(db, who)
    for ref in refs:
        uid, rev = ref["id"], ref["revision"]
        event = memory_events.lookup(db, who, uid, rev)
        if not event or not _read_grant(db, who, provider, event):
            return []
        document = history_index.current(db, who, queue, event, hints)
        card = document or curator_source.load(db, who, event, hints)
        if (not card or card["metadata"] or not card["body"].strip()
                or card["branch"] is None or card["bucket"] == "review"):
            return []
        # A planner result can veto reuse but cannot grant access to a source.
        prior = db.execute("""SELECT plan FROM curator_plans WHERE project=? AND owner=?
            AND note=? AND revision=? AND generation=? AND event=?""",
            (*who, uid, rev, mode["generation"], event["id"])).fetchone()
        if prior:
            plan = json.loads(prior[0])
            if document:
                # The old local classification may have been title-only. Never
                # promote a rejected full-text evaluation to the document lane.
                if not plan.get("metadata"):
                    return []
                plan = dict(plan, metadata=False)
            if plan.get("model") == "undone" or not brain_filing.eligible(card, plan):
                return []
        note = document or evidence.source(db, who, event, hints)
        if (any(card[k] != note[k] for k in ("id", "revision", "title", "body", "kind", "record"))
                or evidence.branch(note) != card["branch"] or len(note["project_keys"]) > 1
                or not evidence.cloud_safe(note) or evidence.has_brief(db, who, note)
                or project_links._EXCLUDE.search(project_links._text(note))):
            return []
        cards.append(card)
        notes.append(note)

    if (len({c["branch"] for c in cards}) != 1 or len({tools.group(n["record"]) for n in notes}) != 1
            or not evolution.reviewable(db, who, notes)
            or agent_routing._conflicts(notes, {"findings": []})):
        return []
    for pair in combinations(notes, 2):
        if evidence.pair_rule(pair, "") == "conflict" or managed_learning._declined(db, who, pair):
            return []

    expected = tools.ASTRA if provider == "astra" else tools.FLASH
    if queue is None:
        # Only the local input validator uses this descriptor. No configured
        # endpoint, key, process-global queue or dispatch capability on reads.
        model = Assistant("", expected, None)
    else:
        if not policy.cloud_allowed(db, who, queue, provider, [c["event"] for c in cards]):
            return []
        model = queue.providers_for(who)[provider]
        if model.model != expected:
            return []
    # Check the complete serialized anonymous source array, including escaping
    # and structure. Never truncate a source or retry with a smaller subset.
    tools.model_input(notes, "organize", model)
    return cards


def load(db, who, queue, refs, provider):
    """Return current authorized cards in request order, or no cards at all."""
    if (provider not in ("astra", "flash") or not isinstance(who, tuple) or len(who) != 2
            or not isinstance(refs, list) or not 1 <= len(refs) <= 5):
        return []
    seen = set()
    for ref in refs:
        if (not isinstance(ref, dict) or ref.keys() != {"id", "revision"}
                or not isinstance(ref["id"], str) or not re.fullmatch("[0-9a-f]{32}", ref["id"])
                or ref["id"] in seen or type(ref["revision"]) is not int or ref["revision"] < 1):
            return []
        seen.add(ref["id"])
    try:
        return _load(db, who, queue, refs, provider)
    except (tools.Obsolete, ValueError, TypeError, KeyError, AttributeError, OverflowError,
            PermissionError, sqlite3.Error):
        return []
