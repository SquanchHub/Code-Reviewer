"""Model provider interface, provider selection and the model request log.

Every model call in Viva goes through a ``ModelProvider`` returned by ``get_provider()``.
``MODEL_PROVIDER=mock`` (the default, used by all development, tests and CI) selects the
deterministic mock; ``MODEL_PROVIDER=gemini`` selects Vertex AI Gemini (added in A-6).

Whatever the provider, ``get_provider()`` wraps it in ``LoggingProvider``, which appends every
request to the JSONL file at ``MODEL_LOG_PATH`` *before* the call is made. The secret-scrub
acceptance test greps this file to prove no planted secret ever reached the model.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T", bound=BaseModel)


# --- errors ----------------------------------------------------------------------------------


class ModelError(Exception):
    """Base class for model failures the application must handle without crashing."""


class ModelUnavailable(ModelError):
    """The model timed out, refused, or could not be reached. Callers show
    "Reviewer is unavailable; your progress is saved" and keep the session resumable."""


class ModelInvalidOutput(ModelError):
    """The model answered, but the output failed schema validation or a protocol rule.
    Callers drop the output or mark the answer "not scored"; it is never shown unchecked."""


# --- messages and tools ----------------------------------------------------------------------


class Message(BaseModel):
    """One chat message. Repo text and student text inside ``content`` must already be
    wrapped in ``<repo_data>`` / ``<student_answer>`` tags by the caller."""

    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_call_id: str | None = None  # role == "tool": which call this result answers
    tool_calls: list[ToolCall] = Field(default_factory=list)  # role == "assistant"


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    arguments: dict[str, Any]


class ToolSpec(BaseModel):
    """A tool offered to the model. ``args_schema`` validates the arguments it sends."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    name: str
    description: str
    args_schema: type[BaseModel]


class AssistantTurn(BaseModel):
    """What ``chat_with_tools`` returns: tool calls to run, or final text (never both)."""

    model_config = ConfigDict(extra="forbid")

    tool_calls: list[ToolCall] = Field(default_factory=list)
    text: str | None = None

    @property
    def is_final(self) -> bool:
        return not self.tool_calls


Message.model_rebuild()


# --- the provider protocol -------------------------------------------------------------------


@runtime_checkable
class ModelProvider(Protocol):
    name: str

    def complete_json(self, messages: list[Message], schema: type[T]) -> T:
        """Return the model's JSON answer validated as ``schema``.

        Raises ``ModelUnavailable`` or ``ModelInvalidOutput``.
        """
        ...

    def chat_with_tools(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantTurn:
        """Run one model turn that may request tool calls. The caller executes the tools,
        appends ``role="tool"`` messages and calls again (at most 6 tool calls per turn).

        Raises ``ModelUnavailable`` or ``ModelInvalidOutput``.
        """
        ...


# --- request log -----------------------------------------------------------------------------

_LOG_LOCK = threading.Lock()


def model_log_path() -> Path:
    """``MODEL_LOG_PATH`` if set, else ``<tmp>/viva/model_requests.jsonl``."""
    configured = os.environ.get("MODEL_LOG_PATH")
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / "viva" / "model_requests.jsonl"


def log_request(
    provider: str,
    method: str,
    messages: list[Message],
    *,
    schema: type[BaseModel] | None = None,
    tools: list[ToolSpec] | None = None,
) -> None:
    """Append one JSON line describing a model request. Never raises: a logging failure
    must not break a review, so it is reported on stderr instead."""
    record = {
        "ts": datetime.now(UTC).isoformat(),
        "provider": provider,
        "method": method,
        "schema": schema.__name__ if schema else None,
        "tools": [t.name for t in tools] if tools else None,
        "messages": [m.model_dump(mode="json") for m in messages],
    }
    path = model_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False)
        with _LOG_LOCK, path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError as exc:  # pragma: no cover - depends on the filesystem
        import sys

        print(f"viva: could not write model request log {path}: {exc}", file=sys.stderr)


class LoggingProvider:
    """Wraps any provider so every request is logged before it is sent."""

    def __init__(self, inner: ModelProvider) -> None:
        self.inner = inner
        self.name = inner.name

    def complete_json(self, messages: list[Message], schema: type[T]) -> T:
        log_request(self.name, "complete_json", messages, schema=schema)
        return self.inner.complete_json(messages, schema)

    def chat_with_tools(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantTurn:
        log_request(self.name, "chat_with_tools", messages, tools=tools)
        return self.inner.chat_with_tools(messages, tools)


# --- selection -------------------------------------------------------------------------------


def get_provider() -> ModelProvider:
    """Return the provider named by ``MODEL_PROVIDER`` (default ``mock``), wrapped in the
    request logger."""
    choice = os.environ.get("MODEL_PROVIDER", "mock").strip().lower()
    if choice == "mock":
        from app.ai.mock import MockProvider

        return LoggingProvider(MockProvider())
    if choice == "gemini":
        try:
            from app.ai.gemini import GeminiProvider  # type: ignore[import-not-found]
        except ImportError as exc:  # until A-6 lands
            raise NotImplementedError("MODEL_PROVIDER=gemini is not implemented yet") from exc
        return LoggingProvider(GeminiProvider())
    raise ValueError(f"Unknown MODEL_PROVIDER {choice!r}; expected 'mock' or 'gemini'")
