"""The optional Hermes provider is imported only when a host registers it."""

from .client import Recall

__all__ = ["Recall", "register"]


def register(ctx):
    from .provider import RecallProvider

    ctx.register_memory_provider(RecallProvider())
