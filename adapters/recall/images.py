"""Explicit text search over individually shared private image descriptions."""

import math
import re
import unicodedata
from urllib.error import HTTPError

from .client import _snippet, blocked

FIELDS = {"id", "title", "caption", "ocr", "labels", "width", "height", "matched", "score", "target"}
LINK = re.compile(r"(?i)://|data:\s*(?:image|application)/|www\.|/Users/|/home/|"
                  r"[a-z]:[\\/]Users[\\/]|\.recallkey|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")


class ImageSearchError(RuntimeError):
    """Only fixed codes may cross host boundaries."""


def payload(query, limit=5, *, target="images"):
    if target != "images" or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("invalid_image_search")
    query = _snippet(query, 2000)
    normalized = unicodedata.normalize("NFKC", query)
    _snippet(normalized, 2000)
    if LINK.search(normalized):
        raise ValueError("invalid_image_search")
    return {"query": query, "limit": limit}


def text(value, size):
    if not isinstance(value, str):
        raise ImageSearchError("invalid_image_response")
    normalized = unicodedata.normalize("NFKC", value)
    if LINK.search(normalized) or blocked(normalized):
        raise ImageSearchError("invalid_image_response")
    return value[:size]


def checked(result, limit):
    if not (isinstance(result, dict) and result.keys() == {"items"}
            and isinstance(result["items"], list) and len(result["items"]) <= limit):
        raise ImageSearchError("invalid_image_response")
    items = []
    for row in result["items"]:
        if not (
            isinstance(row, dict) and row.keys() == FIELDS
            and row["target"] == "images"
            and isinstance(row["id"], str) and re.fullmatch("[0-9a-f]{32}", row["id"])
            and all(type(row[k]) is int and 0 < row[k] <= 2**53 - 1 for k in ("width", "height"))
            and type(row["score"]) in (int, float) and math.isfinite(row["score"])
            and all(isinstance(row[k], list) and len(row[k]) <= 64 for k in ("labels", "matched"))
        ):
            raise ImageSearchError("invalid_image_response")
        items.append(dict(
            row, title=text(row["title"], 200), caption=text(row["caption"], 500),
            ocr=text(row["ocr"], 500), labels=[text(v, 80) for v in row["labels"]],
            matched=[text(v, 80) for v in row["matched"]],
        ))
    return {"items": items}


def search(request, query, limit=5, *, target="images"):
    try:
        body = payload(query, limit, target=target)
    except ValueError:
        raise ImageSearchError("invalid_image_search") from None
    try:
        grants = request("capabilities")
        if grants.get("access") not in ("read", "write") or grants.get("private") is not True:
            raise ImageSearchError("unauthorized")
        return checked(request("images/search", body), limit)
    except ImageSearchError:
        raise
    except HTTPError as exc:
        exc.close()
        if exc.code in (401, 403):
            raise ImageSearchError("unauthorized") from None
        if exc.code in (404, 405, 501, 503):
            raise ImageSearchError("image_search_unavailable") from None
        if exc.code in (400, 422):
            raise ImageSearchError("invalid_image_search") from None
        if exc.code == 429:
            raise ImageSearchError("rate_limited") from None
        raise ImageSearchError("request_failed") from None
    except PermissionError:
        raise ImageSearchError("unauthorized") from None
    except Exception:
        raise ImageSearchError("request_failed") from None
