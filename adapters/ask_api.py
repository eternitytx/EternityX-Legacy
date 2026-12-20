"""Strict question schemas and the local-only retrieval bridge."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from .recall import ask
from file_guard import local_scan


class LocalQuestion(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    query: str = Field(min_length=2, max_length=400)
    limit: int = Field(default=6, ge=1, le=8)
    topic: str = Field(default="", max_length=80)
    branch: str = Field(default="", max_length=120)
    depth: Literal["auto", "fast", "smart", "deep", "explore"] = "auto"

    @model_serializer(mode="wrap")
    def omit_unspecified_depth(self, handler):
        data = handler(self)
        if "depth" not in self.model_fields_set:
            data.pop("depth", None)
        return data


class ConsultQuestion(LocalQuestion):
    """Only selectors. Bindings, identity and eligible sources are server-owned."""

    @model_validator(mode="after")
    def validate_consult(self):
        from agent_tools import sensitive

        data = ask.consult_payload(consent=True, **self.model_dump())
        for key in ("query", "topic", "branch"):
            if sensitive(data[key]):
                raise ValueError("invalid_consult")
            setattr(self, key, data[key])
        return self


class Source(BaseModel):
    id: str
    revision: int
    title: str
    excerpt: str
    client: str
    scope: Literal["private", "shared"]
    kind: str
    topic: str
    branch: str
    stage: str


class LocalAnswer(BaseModel):
    answer: str
    sources: list[Source]
    steps: list[str]
    needs_review: bool


def collect(store, actor, arguments):
    if actor["access"] not in ("read", "write", "studio") or (arguments.get("topic") and not actor["private"]):
        raise ask.AskError("unauthorized")
    try:
        body = ask.payload(**arguments)
        import agent_ask

        # Pre-0.7 local engines have a single retrieval policy.
        if "depth" not in agent_ask.Request.model_fields:
            body.pop("depth", None)
        question = agent_ask.Request(**body)
        with local_scan():
            result = agent_ask.collect(store, actor, question)
        return ask.checked(result, body, private=bool(actor["private"]))
    except ModuleNotFoundError as exc:
        if exc.name == "agent_ask":
            raise ask.AskError("ask_unavailable") from None
        raise ask.AskError("request_failed") from None
    except PermissionError:
        raise ask.AskError("unauthorized") from None
    except ValueError:
        raise ask.AskError("invalid_ask") from None
    except ask.AskError:
        raise
    except Exception:
        raise ask.AskError("request_failed") from None
