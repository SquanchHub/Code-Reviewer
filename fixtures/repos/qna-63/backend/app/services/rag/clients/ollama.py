"""
Ollama generation client (docs/design-rag.md §7.2, §6.8, §11).

Two calls: `list_models` (`GET /api/tags`, the "is this model pulled" check of
§7 step 0) and `chat` (`POST /api/chat` with `stream: false`). The client never
pulls a model; models come only from the ollama-init service.

Every call is bounded by `asyncio.timeout` around the whole request, not just
httpx's per-operation timeout, which resets on every read (§6.8). On timeout
the request is cancelled, httpx closes the connection (Ollama has no cancel
endpoint; a closed connection is what stops generation, [VERIFY M13]), and only
then does OllamaTimeout propagate. A caller holding the heavy-work limiter
around `chat` therefore releases its slot after the connection is closed.
Partial output is never read or returned.

Every failure surfaces as OllamaError (or a subclass) carrying only the
exception class, never Ollama's error text, which may echo the prompt.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from ....config import settings


class OllamaError(Exception):
    """Ollama unreachable, returned an error, or sent an unusable response."""


class OllamaTimeout(OllamaError):
    """The call exceeded its total wall-time bound and was cancelled."""


class ModelNotPulled(OllamaError):
    """Ollama answered 404 for the requested model."""


@dataclass(frozen=True)
class ChatResult:
    content: str  # verbatim; the caller decides what empty output means (§7 step 6)
    done_reason: str | None
    prompt_eval_count: int | None  # compared with our own count in M11
    eval_count: int | None
    load_duration_ms: int | None  # cold-load time, recorded by M8

    @property
    def truncated(self) -> bool:
        """Generation stopped at `num_predict` (§7 step 6)."""
        return self.done_reason == "length"


def generation_options() -> dict[str, int | float]:
    """The fixed sampling options of §7.2, identical for live and compare."""
    return {
        "temperature": 0,
        "seed": settings.RAG_SEED,
        "num_predict": settings.RAG_NUM_PREDICT,
        "num_ctx": settings.RAG_NUM_CTX,
    }


def _client(
    timeout: float, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.OLLAMA_URL, timeout=timeout, transport=transport
    )


async def _request_json(
    method: str,
    path: str,
    *,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    json: dict | None = None,
    not_found: type[OllamaError] = OllamaError,
) -> dict:
    try:
        # The client lives inside the timeout block, so a timeout closes the
        # connection before TimeoutError leaves this function.
        async with asyncio.timeout(timeout):
            async with _client(timeout, transport) as client:
                resp = await client.request(method, path, json=json)
                if resp.status_code == 404:
                    raise not_found(f"{method} {path}: 404")
                resp.raise_for_status()
                body = resp.json()
    except OllamaError:
        raise
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise OllamaTimeout(f"{method} {path}: no response within {timeout}s") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise OllamaError(f"{method} {path} failed: {type(exc).__name__}") from exc
    if not isinstance(body, dict):
        raise OllamaError(f"{method} {path}: unexpected response shape")
    return body


def _optional_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _with_tag(model: str) -> str:
    """Ollama reads a name without a tag as `:latest`."""
    return model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"


async def list_models(
    *, timeout: float, transport: httpx.AsyncBaseTransport | None = None
) -> list[str]:
    """Names of the models Ollama has pulled (`GET /api/tags`)."""
    body = await _request_json("GET", "/api/tags", timeout=timeout, transport=transport)
    try:
        return [str(m["name"]) for m in body["models"]]
    except (KeyError, TypeError) as exc:
        raise OllamaError("GET /api/tags: unexpected response shape") from exc


async def is_model_pulled(
    model: str,
    *,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> bool:
    """Whether `model` is pulled. Exact tag match: no fallback to a sibling tag."""
    names = await list_models(timeout=timeout, transport=transport)
    return _with_tag(model) in {_with_tag(n) for n in names}


async def chat(
    model: str,
    system_prompt: str,
    user_message: str,
    *,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> ChatResult:
    """One non-streaming chat completion, bounded by `timeout` seconds in total.

    `timeout` is OLLAMA_TIMEOUT_S for compare and LIVE_OLLAMA_TIMEOUT_S for
    live answers (§7.2). The time includes any model load.
    """
    body = await _request_json(
        "POST",
        "/api/chat",
        timeout=timeout,
        transport=transport,
        not_found=ModelNotPulled,
        json={
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "stream": False,
            "options": generation_options(),
        },
    )
    message = body.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or body.get("done") is not True:
        raise OllamaError("POST /api/chat: unexpected response shape")
    done_reason = body.get("done_reason")
    load_ns = _optional_int(body.get("load_duration"))
    return ChatResult(
        content=content,
        done_reason=done_reason if isinstance(done_reason, str) else None,
        prompt_eval_count=_optional_int(body.get("prompt_eval_count")),
        eval_count=_optional_int(body.get("eval_count")),
        load_duration_ms=None if load_ns is None else load_ns // 1_000_000,
    )
