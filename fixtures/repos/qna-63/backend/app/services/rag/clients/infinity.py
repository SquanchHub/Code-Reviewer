"""
Infinity embeddings client (docs/design-rag.md §11).

Infinity speaks the OpenAI-style `POST /embeddings` API. Every call is async
and bounded in total by `asyncio.timeout` (§6.9): httpx's own timeout applies
per connect, read or write, so a response that keeps arriving slowly would
never trip it. Every failure surfaces as InfinityError, which callers map to
their own error code (`embed_error`, §6.5).

Infinity does **not** reject an unknown model name when it serves a single
model: it embeds with the served model and returns 200 (§17.1). So whether a
profile's model is served must be checked with `list_models()`, never inferred
from `embed()` succeeding.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence

import httpx

from ....config import settings


class InfinityError(Exception):
    """Infinity unreachable, timed out, or returned an unusable response."""


# When each model last embedded successfully (time.monotonic()), and how many
# embeds are in flight per model, so the keep-warm loop pings only models
# that are idle (keepwarm.py, §10.3).
_last_embedded: dict[str, float] = {}
_in_flight: dict[str, int] = {}


def last_embedded(model: str) -> float | None:
    return _last_embedded.get(model)


def in_flight(model: str) -> int:
    return _in_flight.get(model, 0)


def _client(
    timeout: float, transport: httpx.AsyncBaseTransport | None
) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.INFINITY_URL, timeout=timeout, transport=transport
    )


async def _request_json(
    method: str,
    path: str,
    *,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None,
    json: dict | None = None,
) -> dict:
    try:
        async with asyncio.timeout(timeout), _client(timeout, transport) as client:
            resp = await client.request(method, path, json=json)
            resp.raise_for_status()
            body = resp.json()
    except (TimeoutError, httpx.HTTPError, ValueError) as exc:
        # Only the exception class: Infinity's error text may echo the input.
        raise InfinityError(f"{method} {path} failed: {type(exc).__name__}") from exc
    if not isinstance(body, dict):
        raise InfinityError(f"{method} {path}: unexpected response shape")
    return body


async def list_models(
    *, timeout: float, transport: httpx.AsyncBaseTransport | None = None
) -> list[str]:
    """The model ids Infinity currently serves (`GET /models`)."""
    body = await _request_json("GET", "/models", timeout=timeout, transport=transport)
    try:
        return [str(m["id"]) for m in body["data"]]
    except (KeyError, TypeError) as exc:
        raise InfinityError("GET /models: unexpected response shape") from exc


async def embed(
    model: str,
    texts: Sequence[str],
    *,
    timeout: float,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[list[float]]:
    """Embed `texts` with `model`, returning one vector per text, in order.

    Callers pass exactly the text to embed (prefix or query instruction
    already applied) and must have checked that it fits the model (§8.5,
    §7 step 2): Infinity truncates over-length input silently.
    """
    if not texts:
        return []
    _in_flight[model] = _in_flight.get(model, 0) + 1
    try:
        body = await _request_json(
            "POST",
            "/embeddings",
            timeout=timeout,
            transport=transport,
            json={"model": model, "input": list(texts)},
        )
    finally:
        _in_flight[model] -= 1
    try:
        by_index = {int(item["index"]): item["embedding"] for item in body["data"]}
    except (KeyError, TypeError, ValueError) as exc:
        raise InfinityError("POST /embeddings: unexpected response shape") from exc
    if sorted(by_index) != list(range(len(texts))):
        raise InfinityError(
            f"POST /embeddings: expected {len(texts)} embeddings, got {len(body['data'])}"
        )
    _last_embedded[model] = time.monotonic()
    return [list(map(float, by_index[i])) for i in range(len(texts))]
