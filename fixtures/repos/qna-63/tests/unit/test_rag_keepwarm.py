"""
Unit tests for the Infinity keep-warm loop (docs/design-rag.md §10.3, v0.13).

Infinity is replaced by fakes of `list_models` and `embed`, so no Docker
stack is needed.

Run with:
    cd tests/unit && pytest test_rag_keepwarm.py -v
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.config import settings
from app.services.rag import keepwarm
from app.services.rag.clients import infinity

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
GTE = "Alibaba-NLP/gte-Qwen2-1.5B-instruct"
# The real client, kept before the fixture replaces it with a recording fake.
REAL_EMBED = infinity.embed


@pytest.fixture
def fake_infinity(monkeypatch):
    state = {"served": [MINILM, GTE], "pings": [], "fail": set()}

    async def list_models(*, timeout):
        assert timeout == settings.INFINITY_MODELS_TIMEOUT_S
        return state["served"]

    async def embed(model, texts, *, timeout):
        state["pings"].append((model, list(texts), timeout))
        if model in state["fail"]:
            raise infinity.InfinityError("POST /embeddings failed: TimeoutError")
        return [[1.0]]

    monkeypatch.setattr(infinity, "list_models", list_models)
    monkeypatch.setattr(infinity, "embed", embed)
    monkeypatch.setattr(infinity, "_last_embedded", {})
    monkeypatch.setattr(infinity, "_in_flight", {})
    return state


async def test_the_first_pass_warms_every_model_under_the_ping_bound(fake_infinity):
    assert await keepwarm.warm_once() == [GTE, MINILM]
    assert fake_infinity["pings"] == [
        (GTE, [keepwarm.WARM_TEXT], settings.RAG_KEEPWARM_TIMEOUT_S),
        (MINILM, [keepwarm.WARM_TEXT], settings.RAG_KEEPWARM_TIMEOUT_S),
    ]
    # Longer than the query bound, which a cold model can outlast.
    assert settings.RAG_KEEPWARM_TIMEOUT_S > settings.INFINITY_TIMEOUT_S


async def test_a_model_in_use_is_not_pinged(fake_infinity, monkeypatch):
    monkeypatch.setattr(infinity, "_last_embedded", {
        MINILM: time.monotonic(),
        GTE: time.monotonic() - settings.RAG_KEEPWARM_INTERVAL_S - 1,
    })  # fmt: skip
    assert await keepwarm.warm_once() == [GTE]
    assert [m for m, _, _ in fake_infinity["pings"]] == [GTE]


async def test_a_failed_ping_is_logged_and_the_other_models_still_warm(fake_infinity):
    fake_infinity["fail"] = {GTE}
    assert await keepwarm.warm_once() == [MINILM]
    assert [m for m, _, _ in fake_infinity["pings"]] == [GTE, MINILM]


async def test_the_loop_survives_infinity_being_down_and_keeps_passing():
    calls = []

    async def warm():
        calls.append(1)
        if len(calls) == 1:
            raise infinity.InfinityError("GET /models failed: ConnectError")
        return []

    task = asyncio.create_task(keepwarm.keepwarm_loop(interval_s=0.01, warm=warm))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(calls) >= 2


async def test_the_first_pass_runs_at_once_not_after_an_interval():
    started = asyncio.Event()

    async def warm():
        started.set()
        return []

    task = asyncio.create_task(keepwarm.keepwarm_loop(interval_s=3600, warm=warm))
    await asyncio.wait_for(started.wait(), timeout=1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_an_interval_of_zero_disables_it():
    async def warm():
        raise AssertionError("no pass expected")

    await asyncio.wait_for(keepwarm.keepwarm_loop(interval_s=0, warm=warm), timeout=1)


async def test_a_model_with_an_embed_in_flight_is_never_pinged(
    fake_infinity, monkeypatch
):
    # gte-Qwen2 has been idle for longer than an interval, so only the
    # in-flight embed (a slow query) can keep it out of the pass.
    monkeypatch.setattr(infinity, "_last_embedded", {
        GTE: time.monotonic() - settings.RAG_KEEPWARM_INTERVAL_S - 1,
    })  # fmt: skip
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(request: httpx.Request) -> httpx.Response:
        entered.set()
        await release.wait()
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    query = asyncio.create_task(
        REAL_EMBED(GTE, ["q"], timeout=5, transport=httpx.MockTransport(slow))
    )
    await asyncio.wait_for(entered.wait(), timeout=1)
    try:
        assert infinity.in_flight(GTE) == 1
        assert await keepwarm.warm_once() == [MINILM]
        assert [m for m, _, _ in fake_infinity["pings"]] == [MINILM]
    finally:
        release.set()
        await query
    assert infinity.in_flight(GTE) == 0
