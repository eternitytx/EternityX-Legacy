"""Read-only investigation on the current receipt. No arbitrary model-supplied queries."""

from ranking import terms
from review_clauses import claims


def _score(probes, text):
    # Matching is a lead, never a vote. Ignore standalone punctuation, dates
    # and one-character tokens. Latin words are matched whole.
    common = probes.intersection(terms(text))
    if len(common) < min(2, len(probes)):
        return 0
    return len(common)


def _probes(clause):
    return {word for word in terms(clause) if len(word) > 1 and not word.isdecimal()}


def inspect_turn(turns, clause):
    """Return stable receipt ordinals. Assistant questions cannot supply evidence."""
    probes = _probes(clause)
    hits = []
    for i, turn in enumerate(turns, 1):
        score = _score(probes, turn["user"].replace("〔本地隔离〕", " "))
        if score:
            hits.append((-score, i))
    return ["U" + str(i) for _, i in sorted(hits)]


def history_limit(db, who):
    """Keep the original history window for owners who did not select a larger budget."""
    import agent_policy
    policy = agent_policy.read(db, who)
    return 12_000 if policy.rounds == 4 and policy.task_tokens >= 50_000 else 4_800


def extend(history, refs, found, found_refs, *, limit=4800):
    """Append without rebinding any offered target or exceeding the disclosure budget."""
    out, bindings = [], {}
    seen = {}
    used = 0
    for source, mapping, initial in ((history, refs, True), (found, found_refs, False)):
        if len(source) != len(mapping) or {item["ref"] for item in source} != mapping.keys():
            raise ValueError("历史引用不完整")
        for item in source:
            uid, rev = mapping[item["ref"]]
            if uid in seen:
                if initial or seen[uid] != rev:
                    raise ValueError("历史修订冲突")
                continue
            if len(out) >= 6 or used + len(item["text"]) > limit:
                if initial:
                    raise ValueError("历史上下文超限")
                continue
            label = "R" + str(len(out) + 1)
            if initial and item["ref"] != label:
                raise ValueError("历史编号发生变化")
            out.append(dict(item, ref=label))
            bindings[label] = (uid, rev)
            used += len(item["text"])
            seen[uid] = rev
    return out, bindings


def search(db, who, queue, note, proof, query, *, limit=4800):
    """Rank against the whole permitted pool, then check the actual safe excerpt."""
    import private_review

    if query not in claims(note["body"]).values() or note["id"] != proof["id"]:
        raise PermissionError("只能查找当前草稿的原始分句")
    probes = _probes(query)
    if not probes:
        return [], {}
    rows, refs = private_review.related(db, who, queue, note, proof, query=query)
    matched = [r for r in rows if _score(probes, r["title"] + " " + r["text"])]
    # A short anaphoric clause can omit the subject. Expand only within
    # previously granted peers of the exact same workspace and topic.
    if proof.get("topic") and len(matched) < 3:
        broader = _probes(note["body"]) - _probes(proof["topic"])
        extra, other = private_review.related(db, who, queue, note, proof, query=note["body"])
        for card in extra:
            uid, rev = other[card["ref"]]
            if ((uid, rev) in [refs[x["ref"]] for x in matched]
                    or not _score(broader, card["title"] + " " + card["text"])):
                continue
            if db.execute("""SELECT 1 FROM draft_checks d JOIN notes n ON n.id=d.note
                    AND n.project=d.project AND n.owner=d.owner WHERE d.project=? AND d.owner=?
                    AND n.id=? AND n.revision=? AND d.state='approved'
                    AND json_extract(d.proof,'$.workspace')=? AND json_extract(d.proof,'$.topic')=?""",
                    (*who, uid, rev, proof["workspace"], proof["topic"])).fetchone():
                label = f"extra{len(refs)}"
                refs[label] = uid, rev
                matched.append(dict(card, ref=label))
    return extend([], {}, matched, {r["ref"]: refs[r["ref"]] for r in matched}, limit=limit)
