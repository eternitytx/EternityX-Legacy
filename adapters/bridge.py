"""Portable event bridge for any host able to run a subprocess and exchange JSON."""

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapters import HandoffError, Recall
from adapters.recall import ask, images
from adapters.recall.client import safe_turn


_ENVELOPE = {
    "event", "role", "consent", "is_bot", "author_is_bot", "agent_id", "author_id",
    "chat_type", "is_group", "turn_author",
}
_ORDINARY_FIELDS = {
    "capabilities": set(), "flush": set(),
    "classify": {"title", "body", "kind"},
    "read": {"id", "target"}, "search": {"query", "limit", "target"},
    "before_turn": {"query", "session_id", "event_id", "turn_id"},
    "after_turn": {"text", "session_id", "event_id", "turn_id"},
}


def _allowed_actor(api, p):
    """The trusted host supplies identity. Never infer it from user text."""
    if p.get("role", "user") != "user" or p.get("consent", True) is not True:
        return False
    if any(p.get(k, False) is not False for k in ("is_bot", "author_is_bot", "is_group")):
        return False
    if p.get("chat_type", "private") not in ("private", "direct", "dm", "personal"):
        return False
    if p.get("agent_id") not in (None, "") or any(
        k in p for k in ("group_id", "channel_id", "parent_session_id", "agent_type")
    ):
        return False
    if api.author is None:
        # A chat marked private without a sender is not a legacy local turn.
        return not p.keys() & {"author_id", "turn_author", "chat_type", "is_group"}
    if not isinstance(api.author, str) or not api.author.strip() or p.get("author_id") != api.author:
        return False
    if "turn_author" in p:
        author = p["turn_author"]
        if (
            not isinstance(author, dict) or author.keys() - {"id", "is_bot"}
            or author.get("id") != api.author or author.get("is_bot", False) is not False
        ):
            return False
    return True


def handle(api, p):
    event = p.get("event")
    if not _allowed_actor(api, p):
        return {"status": "ignored"}
    # Do not silently treat unknown sender or group metadata as local input.
    if event in _ORDINARY_FIELDS and p.keys() - _ENVELOPE - _ORDINARY_FIELDS[event]:
        return {"status": "ignored"}
    if event == "capabilities":
        return api.request("capabilities")
    if event == "classify":
        title, body, kind = p["title"], p["body"], p.get("kind", "fact")
        return api.classify(title, body, kind)
    if event == "flush":
        return {"flushed": api.flush()}
    if event in ("project_event", "dossier", "handoff", "ask", "consult", "propose_project"):
        if p.get("role") != "user" or p.get("consent") is not True:
            return {"status": "ignored"}
        fields = {k: v for k, v in p.items() if k not in _ENVELOPE}
        if event in ("ask", "consult"):
            try:
                if event == "consult":
                    return ask.consult(api, dict(fields, consent=p["consent"]))
                return ask.request(api.request, fields)
            except ask.AskError as exc:
                return {"error": str(exc)}
        if event == "propose_project":
            from adapters.recall.project import DraftError

            try:
                return api.propose_project(**fields, consent=True)
            except DraftError as exc:
                return {"error": str(exc)}
        if event == "handoff":
            if not fields.keys() <= {"topic", "branch", "limit", "budget", "focus"}:
                raise ValueError("Unexpected handoff fields")
            return api.handoff(**fields)
        if event == "dossier":
            if fields:
                raise ValueError("Unexpected dossier fields")
            return api.dossier()
        # The keyword-only signature rejects unknown input, including role
        # overrides, raw messages, transcripts, and caller-supplied authority.
        result = api.submit_project_event(**fields, consent=True)
        if not result:
            return {"status": "ignored"}
        return {k: v for k, v in result.items() if k in ("id", "status", "scope", "revision")}
    if event == "search" and p.get("target") == "images":
        fields = {k: v for k, v in p.items() if k not in _ENVELOPE}
        try:
            return images.search(api.request, **fields)
        except (TypeError, ValueError):
            return {"error": "invalid_image_search"}
        except images.ImageSearchError as exc:
            return {"error": str(exc)}
    if event == "search":
        return {"items": api.search(p["query"], p.get("limit", 5), target=p.get("target", "memories"))}
    if event == "read":
        return api.read(p["id"], target=p.get("target", "memories"))
    if event == "before_turn":
        context, _ = api.automatic_context(p["query"])
        return {"context": context}
    if event == "after_turn":
        if p.get("role") != "user" or not safe_turn(p["text"], 820):
            return {"status": "ignored"}
        result = api.submit(p["text"], p.get("session_id", ""), p.get("event_id", ""))
        if not result:
            return {"status": "ignored"}
        return {k: v for k, v in result.items() if k in ("id", "status", "scope", "revision")}
    raise ValueError("Unknown event")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    opts = parser.parse_args()
    api = Recall(opts.config)
    for line in sys.stdin:
        try:
            if len(line) > 32768:
                raise ValueError()
            output = handle(api, json.loads(line))
        except HandoffError as exc:
            output = {"error": exc.code}
        except (ValueError, TypeError, KeyError, AttributeError):
            output = {"error": "invalid_event"}
        except Exception:
            output = {"error": "request_failed"}
        print(json.dumps(output, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
