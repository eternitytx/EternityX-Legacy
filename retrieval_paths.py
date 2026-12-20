"""Bounded retrieval choices shared by foreground reads and offline replay."""

import logging
import re

import agent_tools
import ask_routes
import lookup_plan
from ranking import normalize, terms

LOG = logging.getLogger(__name__)
_TOPIC = re.compile(r"^([\w -]{2,26}?)\s*(?:项目|系统|方案|设备|服务|应用)(?:的)?\s*(.*)$")
_ENTITY = re.compile(r"^([a-z][a-z0-9_-]{1,23})(?:的|\s+)(.+)$")
_TAIL = re.compile(r"(?:是|为|叫|在)?(?:哪里|哪儿|哪台|哪个|谁|是|为)$")


def current(db, queue, actor, call, query, branch, sent):
    """Only inspect a verified, newly linked turn in its own read transaction."""
    if not queue:
        return None
    try:
        import retrieval_policy

        if not lookup_plan.safe(query):
            return None
        policy = retrieval_policy.current(db, queue, actor, call, query, branch, sent)
        if policy:
            return dict(id=policy["id"], weight=policy["weight"], flash=policy["flash"],
                        preflight=False, saved=False, ms=0, error=False)
    except Exception as exc:
        # An unavailable optimizer must not affect the original read or expose its contents.
        LOG.warning("Retrieval policy unavailable (%s)", type(exc).__name__)
    return None


def needs_flash(query, trace, items):
    """A ranking change must never turn a previously local question into a cloud request."""
    weak = len(items) == 1 and items[0]["similarity"] < .55
    route = lookup_plan.route(query, dict(trace, weak_match=weak), items)
    return bool(route and route[0] == "flash")


def _compact(original):
    return re.sub("[吗呢]$", "", ask_routes.reformulate(original)).strip()


def _anchor(phrase):
    return _TOPIC.fullmatch(phrase) or _ENTITY.fullmatch(phrase)


def preflight(query, mode):
    """One in-memory hint for an existing Flash route, never a replacement query."""
    if mode not in ("compact", "anchor"):
        return ()
    original = normalize(query)
    if ask_routes.negative_request(original) or ask_routes.requested_window(original):
        return ()
    phrase = _compact(original)
    if mode == "anchor":
        # Keep the explicit entity and attribute. Don't invent a missing project name.
        match = _anchor(phrase)
        if not match:
            return ()
        phrase = " ".join((match[1].strip(), _TAIL.sub("", match[2]).strip())).strip()
    try:
        return lookup_plan.parse({"terms": [phrase]}, query)
    except ValueError:
        return ()


def sufficient(trace, items, *, query):
    """Only a single, strong, lexical hit admitted under the original query saves Flash."""
    if (len(items) != 1 or not items[0]["keyword"] or items[0]["similarity"] < .55
            or not trace.get("reranked") or trace.get("ambiguous") or trace.get("followup")
            or trace.get("confirmed_alias")):
        return False
    # Similar language about a different project is not a reason to skip the original route.
    quote = normalize(items[0]["title"] + " " + items[0]["excerpt"])
    phrase = _compact(normalize(query))
    if anchor := _anchor(phrase):
        name = anchor[1].strip()
        return bool(name and name in quote and terms(name) <= terms(quote))
    return bool(phrase and (phrase in quote or agent_tools._supported(
        ask_routes.signals(phrase) & ask_routes.signals(quote))))
