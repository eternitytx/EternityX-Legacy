"""Current-turn intake behind a trusted, separately authenticated ChatGPT adapter.

No history API, account lookup, implicit consent, credential handling or external I/O.
The caller, never the model or request body, supplies verified delivery metadata.
"""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path

from .r10_sources import execute, require


@dataclass(frozen=True, repr=False)
class Identity:
    """Opaque identifiers from the trusted route. They are not authorization by themselves."""
    owner: str
    workspace: str
    account: str
    stream: str

    def source(self):
        parts = (self.owner, self.workspace, self.account, self.stream)
        require(all(type(x) is str and 0 < len(x) <= 256 and x.isprintable() and x == x.strip()
                    for x in parts), "missing_source")
        raw = json.dumps(["chatgpt/1", *parts], ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()


@dataclass(frozen=True)
class Grant:
    """Private adapter state only. Do not pass this object to a tool or chat client."""
    state: Path = field(repr=False)
    source: str = field(repr=False)
    epoch: str = field(repr=False)

    @classmethod
    def enable(cls, state, *, current, head, confirmed):
        """Record the verified upstream's current sequence without requesting its history."""
        require(confirmed is True, "explicit_consent_required")
        state = Path(state)
        source = _verified_source(current)
        first = execute(state, source, "allow-feed", head=head)
        return cls(state, source, first["epoch"])

    def cursor(self, *, current):
        require(_verified_source(current) == self.source, "source_changed")
        return execute(self.state, self.source, "cursor", expected_epoch=self.epoch)["cursor"]

    def accept(self, *, current, sequence, excerpt, confirmed):
        """Exactly one user-approved excerpt. A gap never triggers a history fetch."""
        require(confirmed is True, "explicit_consent_required")
        require(type(sequence) is int and 0 < sequence < 2**63, "invalid_sequence")
        require(type(excerpt) is str and 0 < len(excerpt) <= 2000, "invalid_excerpt")
        require(_verified_source(current) == self.source, "source_changed")
        item = dict(seq=sequence, text=excerpt)
        return execute(self.state, self.source, "push",
                       batch=dict(epoch=self.epoch, after=sequence-1, items=[item]))

    def receive_next(self, *, current, fetch):
        """Poll once using a trusted, source-bound callback. Never backfill a gap."""
        after = self.cursor(current=current)
        require(callable(fetch), "verified_route_required")
        event = fetch(source=self.source, after=after, limit=1)
        if event is None:
            require(self.cursor(current=current) == after, "cursor_changed")
            return dict(status="idle", cursor=after)
        require(type(event) is dict and set(event) == {"identity", "sequence", "excerpt", "confirmed"}
                and type(event["identity"]) is Identity and event["identity"].source() == self.source,
                "source_changed")
        require(type(event["sequence"]) is int and event["sequence"] == after + 1, "sequence_gap")
        return self.accept(current=current, sequence=event["sequence"], excerpt=event["excerpt"],
                           confirmed=event["confirmed"])

    def revoke(self, *, confirmed):
        """Local owner action. This still works after upstream access is removed."""
        require(confirmed is True, "explicit_consent_required")
        return execute(self.state, self.source, "revoke", expected_epoch=self.epoch)


def _verified_source(current):
    require(callable(current), "verified_route_required")
    identity = current()
    require(type(identity) is Identity, "verified_route_required")
    return identity.source()
