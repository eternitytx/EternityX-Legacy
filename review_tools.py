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


def extend(history, refs, found, found_refs):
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
            if len(out) >= 6 or used + len(item["text"]) > 4800:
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


def search(db, who, queue, note, proof, query):
    """Rank against the whole permitted pool, then check the actual safe excerpt."""
    import private_review

    if query not in claims(note["body"]).values() or note["id"] != proof["id"]:
        raise PermissionError("只能查找当前草稿的原始分句")
    probes = _probes(query)
    if not probes:
        return [], {}
    rows, refs = private_review.related(db, who, queue, note, proof, query=query)
    matched = [r for r in rows if _score(probes, r["title"] + " " + r["text"])]
    return extend([], {}, matched, {r["ref"]: refs[r["ref"]] for r in matched})
