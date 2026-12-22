"""Offline, read-only inspection of owner-selected portable exports."""
import json
import re

import snapshots
import r10_storage_chain as chain
from r10_storage_chain import require


def point(rows, who, uid, revision):
    # The chain contains portable records, not the source database or its indexes.
    # Extract identifiers only. Do not restore it, write any files, or expose titles.
    lines = iter(rows)
    first = next(lines)
    require(first.startswith(b"["))
    header = json.loads(first[1:])
    layout = header["tables"]
    require(header["format"] == snapshots._JSON_VERSION and header["schema"] == 2
            and set(snapshots.TABLES) <= layout.keys()
            and list(layout) == [t for t in snapshots._JSON_TABLES if t in layout])
    needle = uid.encode("ascii")
    owner = (who[0], who[1], "owner")
    current = None
    versions = set()
    linked = False
    for name, (columns, count) in layout.items():
        require(type(count) is int and 0 <= count <= len(rows) and type(columns) is list)
        if name == "members":
            require(count == 1)
        for _ in range(count):
            line = next(lines)
            require(line.startswith(b","))
            if name != "members" and needle not in line:
                continue
            values = json.loads(line[1:])
            require(isinstance(values, list) and len(values) == len(columns))
            item = dict(zip(columns, values))
            if name == "members":
                require((item["project"], item["user"], item["role"]) == owner)
            elif name == "notes" and item["id"] == uid:
                require(current is None and (item["project"], item["owner"]) == who
                        and type(item["revision"]) is int and 0 < item["revision"] <= revision)
                current = item["revision"]
            elif name == "revisions" and item["note"] == uid:
                value = item["revision"]
                require(type(value) is int and 0 < value <= revision and value not in versions)
                versions.add(value)
            else:
                # Conservative: even an indirect reference in another record is a blocker.
                linked = True
    require(next(lines) == b"]\n" and next(lines, None) is None)
    require((current is None and not versions)
            or (current is not None and current in versions and max(versions) == current))
    return dict(present=current is not None, exact_revision=revision in versions,
                revisions=len(versions), referenced=linked)


def exports(selected, who, uid, revision):
    """Trusted local caller supplies the owner and original export digests."""
    require(type(selected) is tuple and len(selected) <= 32 and len(who) == 2
            and re.fullmatch("[0-9a-f]{32}", uid) and type(revision) is int and revision > 0)
    seen = set()
    points = []
    for path, expected in selected:
        path = chain.destination(path)
        require(path not in seen)
        seen.add(path)
        data = chain.read(path)
        require(len(data) <= chain.LIMIT and chain.digest(data) == expected)
        points.append(point(data.splitlines(keepends=True), who, uid, revision))
    return dict(coverage="selected_exports_only", checked=len(points),
                copies=sum(p["present"] for p in points),
                exact_copies=sum(p["exact_revision"] for p in points),
                referenced=sum(p["referenced"] for p in points))
