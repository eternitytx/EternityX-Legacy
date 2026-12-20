"""Private project drafts shared by MCP, native Hermes and explicit host calls."""

import json
import unicodedata
from urllib.error import HTTPError

from .client import PROJECT_STAGES, _snippet, blocked, fingerprint

NAME = "recall_propose_project"
DESCRIPTION = (
    "Only after the user explicitly approves this submission, set consent=true and submit "
    "one private reported project draft for review. Use a stable event_id, exact Git branch "
    "and short evidence. Never send transcripts, credentials or file contents. "
    "Retry only with the same event_id and unchanged fields."
)


def schema():
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["topic", "title", "body", "event_id", "consent"],
        "properties": {
            "topic": {"type": "string", "minLength": 1, "maxLength": 80},
            "title": {"type": "string", "minLength": 1, "maxLength": 100},
            "body": {"type": "string", "minLength": 1, "maxLength": 800},
            "event_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "consent": {"type": "boolean", "const": True},
            "branch": {"type": "string", "maxLength": 120, "default": ""},
            "stage": {"type": "string", "enum": list(PROJECT_STAGES), "default": "unknown"},
            "evidence": {"type": "string", "maxLength": 300, "default": ""},
        },
    }


def payload(*, topic, title, body, event_id, consent, branch="", stage="unknown", evidence=""):
    if consent is not True or stage not in PROJECT_STAGES:
        raise ValueError("invalid_project_draft")
    if (
        not isinstance(event_id, str) or not 1 <= len(event_id) <= 256
        or not event_id.isprintable() or not event_id.strip()
    ):
        raise ValueError("invalid_project_draft")

    def clean(value, size, required=True):
        text = _snippet(value, size, required)
        _snippet(unicodedata.normalize("NFKC", text), size, required)
        return text

    title, body = clean(title, 100), clean(body, 800)
    if blocked(title + " " + body):
        raise ValueError("invalid_project_draft")
    return dict(
        title=title, body=body, kind="event", scope="private", status="draft",
        event_id=fingerprint(json.dumps([NAME, event_id])),
        record=dict(
            topic=clean(topic, 80), branch=clean(branch, 120, False), stage=stage,
            evidence=clean(evidence, 300, stage not in ("unknown", "proposed")),
            certainty="reported",
        ),
    )


def allowed(grants):
    return (
        grants.get("access") == "write" and grants.get("private") is True
        and NAME in grants.get("tools", [])
    )


class DraftError(RuntimeError):
    """Only fixed codes may cross the tool boundary."""


def submit(request, arguments):
    try:
        data = payload(**arguments)
    except (ValueError, TypeError):
        raise DraftError("invalid_project_draft") from None
    try:
        grants = request("capabilities")
        if grants.get("access") != "write" or grants.get("private") is not True:
            raise DraftError("unauthorized")
        if not allowed(grants):
            raise DraftError("project_draft_unavailable")
        result = request("memories", data)
        # A replay after human review must never re-open or relabel the note.
        if result["status"] != "draft" or result["scope"] != "private":
            raise DraftError("draft_no_longer_pending")
        return {key: result[key] for key in ("id", "revision", "scope", "status")}
    except DraftError:
        raise
    except HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            raise DraftError("unauthorized") from None
        if exc.code in (400, 409, 422):
            raise DraftError("project_draft_rejected") from None
        raise DraftError("request_failed") from None
    except PermissionError:
        raise DraftError("unauthorized") from None
    except ValueError:
        raise DraftError("project_draft_rejected") from None
    except Exception:
        raise DraftError("request_failed") from None
