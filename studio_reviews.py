"""Private Studio review. Every decision uses one current-revision database snapshot."""

from collections import defaultdict
import json
import time
from typing import Annotated, Literal

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import dossier
from memory import new_id, stamp
import review


Identifier = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Revision = Annotated[int, Field(gt=0)]


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Identifier
    revision: Revision
    action: Literal["accept", "keep"]


class Replacement(Decision):
    action: Literal["replace"]
    target_id: Identifier
    target_revision: Revision


class Undo(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    receipt: Identifier


def require_current(valid):
    if not valid:
        raise HTTPException(409, "记录、匹配或回执已变化，请刷新后复核。")


class Queue:
    def __init__(self, store, db, actor):
        self.store, self.db, self.actor = store, db, actor
        self.identity = (actor["project"], actor["user"])
        # A session may have expired or been revoked while waiting for BEGIN IMMEDIATE.
        if actor["access"] != "studio" or not actor["private"] or not db.execute(
            """SELECT 1 FROM clients WHERE project=? AND user=? AND id=? AND hash=?
               AND access='studio' AND private=1 AND (expires=0 OR expires>?)""",
            (*self.identity, actor["id"], actor["hash"], time.time()),
        ).fetchone():
            raise PermissionError("私人管理凭证无效")

        self.notes = {}
        self.records = {}
        self.active = defaultdict(list)
        self.indexes = {}
        for row in dossier.rows(db, actor, False):
            note = dict(row)
            meta = json.loads(note.pop("payload"))
            self.notes[note["id"]] = note
            self.records[note["id"]] = meta
            if note["status"] == "active":
                self.active[meta["topic"], meta["branch"]].append(row)

    def public(self, note):
        return dict(self.store.public(note, self.actor), record=self.records[note["id"]])

    def check(self, note, exclude=None):
        meta = self.records[note["id"]]
        group = meta["topic"], meta["branch"]
        rows = self.active[group]
        if group in self.indexes:
            rows = self.indexes[group].candidates(note, meta["stage"])
        return review.preview(
            self.db, self.actor, note["title"], note["body"], note["kind"], meta, "draft",
            active=(r for r in rows if r["id"] != exclude),
        )

    def reversible(self, row):
        candidate = self.notes.get(row["candidate"])
        status = "archived" if row["action"] == "keep" else "active"
        if not candidate or (candidate["revision"], candidate["status"]) != (
            row["candidate_revision"], status
        ):
            return False
        if row["action"] != "replace":
            return row["target"] is None and row["target_revision"] is None
        target = self.notes.get(row["target"])
        if not target or (target["revision"], target["status"]) != (
            row["target_revision"], "archived"
        ):
            return False
        # Simulate demoting the candidate before bringing back the old statement.
        return not self.check(target, exclude=candidate["id"])["matches"]

    def listing(self):
        items, recent = [], []
        groups = defaultdict(int)
        for uid, note in self.notes.items():
            if note["status"] == "draft":
                meta = self.records[uid]
                groups[meta["topic"], meta["branch"]] += 1
        for group, count in groups.items():
            if count > 1 and self.active[group]:
                self.indexes[group] = review.ReviewIndex(self.active[group])
        for note in self.notes.values():
            if note["status"] != "draft":
                continue
            verdict = self.check(note)
            matches = [
                dict(note=self.public(self.notes[m["id"]]), rule=m["rule"], reason=m["reason"])
                for m in verdict["matches"]
            ]
            items.append(dict(candidate=self.public(note), matches=matches,
                              rule=verdict["rule"] if matches else "clear"))
        for row in self.db.execute(
            "SELECT * FROM review_receipts WHERE project=? AND owner=? ORDER BY rowid DESC",
            self.identity,
        ):
            if self.reversible(row):
                recent.append(dict(
                    receipt=row["receipt"], action=row["action"],
                    candidate=self.public(self.notes[row["candidate"]]),
                    target=self.public(self.notes[row["target"]]) if row["target"] else None,
                ))
                if len(recent) == 20:
                    break
        return dict(version=1, items=items, recent=recent)

    def transition(self, note, status):
        updated = dict(note, status=status, revision=note["revision"] + 1, updated=stamp())
        self.store._write_revision(self.db, self.actor, updated, self.records[note["id"]])
        return updated

    def resolve(self, command):
        note = self.notes.get(command.id)
        require_current(note and note["revision"] == command.revision and note["status"] == "draft")
        verdict = self.check(note)
        matches = verdict["matches"]
        target = None
        if command.action == "accept":
            require_current(not matches)
        elif command.action == "replace":
            require_current(
                len(matches) == 1 and verdict["rule"] == "conflict"
                and matches[0]["id"] == command.target_id
                and matches[0]["revision"] == command.target_revision
            )
            target = self.transition(self.notes[command.target_id], "archived")
        candidate = self.transition(note, "archived" if command.action == "keep" else "active")
        receipt = new_id()
        self.db.execute(
            """INSERT INTO review_receipts
               (receipt,project,owner,action,candidate,candidate_revision,target,target_revision)
               VALUES(?,?,?,?,?,?,?,?)""",
            (receipt, *self.identity, command.action, candidate["id"], candidate["revision"],
             target and target["id"], target and target["revision"]),
        )
        return dict(version=1, receipt=receipt)

    def undo(self, receipt):
        row = self.db.execute(
            "SELECT * FROM review_receipts WHERE project=? AND owner=? AND receipt=?",
            (*self.identity, receipt),
        ).fetchone()
        require_current(row and self.reversible(row))
        self.transition(self.notes[row["candidate"]], "draft")
        if row["target"]:
            self.transition(self.notes[row["target"]], "active")
        # Inserting the new revision consumes its receipt via expire_review.
        return dict(version=1, undone=True)


def mount(app, store, admin):
    @app.get("/v1/studio/reviews")
    def reviews(c=Depends(admin)):
        with store.db() as db:
            db.execute("BEGIN")
            return Queue(store, db, c).listing()

    @app.post("/v1/studio/reviews/resolve")
    def resolve(p: Decision | Replacement, c=Depends(admin)):
        with store.db(True) as db:
            return Queue(store, db, c).resolve(p)

    @app.post("/v1/studio/reviews/undo")
    def undo(p: Undo, c=Depends(admin)):
        with store.db(True) as db:
            return Queue(store, db, c).undo(p.receipt)
