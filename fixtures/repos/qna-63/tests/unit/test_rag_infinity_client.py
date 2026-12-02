"""
Unit tests for the Infinity embeddings client (docs/design-rag.md §11).

Infinity is replaced by an httpx.MockTransport, so no Docker stack is needed.
The live round trip is covered by tests/integration/test_rag_clients.py.

Run with:
    cd tests/unit && pytest test_rag_infinity_client.py -v
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest

from app.services.rag.clients import infinity
from app.services.rag.clients.infinity import InfinityError

MODEL = "sentence-transformers/all-MiniLM-L6-v2"


def _transport(handler):
    return httpx.MockTransport(handler)


async def test_embed_returns_vectors_in_input_order():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        # Out of order on purpose: the client must sort by `index`.
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [0.0, 1.0]},
                    {"index": 0, "embedding": [1.0, 0.0]},
                ]
            },
        )

    vectors = await infinity.embed(
        MODEL, ["a", "b"], timeout=5, transport=_transport(handler)
    )
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert seen["path"] == "/embeddings"
    assert seen["body"] == {"model": MODEL, "input": ["a", "b"]}


async def test_embed_empty_input_makes_no_request():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    assert (
        await infinity.embed(MODEL, [], timeout=5, transport=_transport(handler)) == []
    )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="boom"),
        httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]}),
        httpx.Response(200, json={"unexpected": True}),
        httpx.Response(200, text="not json"),
        httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [1.0]},
                    {"index": 0, "embedding": [1.0]},
                ]
            },
        ),
    ],
    ids=["http-500", "count-mismatch", "no-data", "not-json", "duplicate-index"],
)
async def test_embed_bad_responses_raise_infinity_error(response):
    with pytest.raises(InfinityError):
        await infinity.embed(
            MODEL, ["a", "b"], timeout=5, transport=_transport(lambda r: response)
        )


async def test_embed_connection_failure_raises_infinity_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(InfinityError):
        await infinity.embed(MODEL, ["a"], timeout=5, transport=_transport(handler))


async def test_list_models_returns_ids():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/models"
        return httpx.Response(
            200, json={"data": [{"id": MODEL}, {"id": "other/model"}]}
        )

    assert await infinity.list_models(timeout=5, transport=_transport(handler)) == [
        MODEL,
        "other/model",
    ]


async def test_list_models_failure_raises_infinity_error():
    with pytest.raises(InfinityError):
        await infinity.list_models(
            timeout=5, transport=_transport(lambda r: httpx.Response(503))
        )


async def _dribbling_server(body: bytes, gap: float, stop: asyncio.Event):
    """A real HTTP server that sends the headers at once, then the body one
    byte every `gap` seconds: each read is quick, the whole response slow."""

    async def handle(reader, writer):
        await reader.readuntil(b"\r\n\r\n")  # the request has a small JSON body
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                     b"Content-Length: %d\r\n\r\n" % len(body))  # fmt: skip
        try:
            for byte in body:
                if stop.is_set():
                    break
                await writer.drain()
                await asyncio.sleep(gap)
                writer.write(bytes([byte]))
            await writer.drain()
        except ConnectionError:
            pass  # the client gave up, as it should
        finally:
            writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


@pytest.mark.parametrize("call", ["embed", "list_models"])
async def test_a_slowly_arriving_response_fails_at_the_total_bound(monkeypatch, call):
    """T6 review of !16: httpx's timeout is per read, so a body that keeps
    arriving would outlast it; asyncio.timeout bounds the whole call."""
    data = {"data": [{"index": 0, "id": MODEL, "embedding": [1.0]}]}
    body = json.dumps(data).encode()
    # Every read is well inside the timeout; the 92-byte body takes ~2 s.
    gap, timeout = 0.02, 0.3
    stop = asyncio.Event()
    server = await _dribbling_server(body, gap, stop)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(infinity.settings, "INFINITY_URL", f"http://127.0.0.1:{port}")
    async with server:
        started = time.monotonic()
        try:
            with pytest.raises(InfinityError, match="TimeoutError"):
                if call == "embed":
                    await infinity.embed(MODEL, ["a"], timeout=timeout)
                else:
                    await infinity.list_models(timeout=timeout)
            assert time.monotonic() - started < timeout + 0.2
        finally:
            stop.set()  # so closing the server doesn't wait out the dribble


async def test_embed_records_when_each_model_last_succeeded(monkeypatch):
    monkeypatch.setattr(infinity, "_last_embedded", {})

    def ok(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    def down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    with pytest.raises(InfinityError):
        await infinity.embed(MODEL, ["a"], timeout=5, transport=_transport(down))
    assert infinity.last_embedded(MODEL) is None  # a failure doesn't count as warm
    before = time.monotonic()
    await infinity.embed(MODEL, ["a"], timeout=5, transport=_transport(ok))
    assert infinity.last_embedded(MODEL) >= before


async def test_the_in_flight_count_drops_on_success_and_on_failure(monkeypatch):
    monkeypatch.setattr(infinity, "_in_flight", {})
    seen = []

    def ok(request: httpx.Request) -> httpx.Response:
        seen.append(infinity.in_flight(MODEL))
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    def broken(request: httpx.Request) -> httpx.Response:
        seen.append(infinity.in_flight(MODEL))
        raise httpx.ConnectError("refused")

    await infinity.embed(MODEL, ["a"], timeout=5, transport=_transport(ok))
    assert infinity.in_flight(MODEL) == 0
    with pytest.raises(InfinityError):
        await infinity.embed(MODEL, ["a"], timeout=5, transport=_transport(broken))
    assert infinity.in_flight(MODEL) == 0
    assert seen == [1, 1]  # counted while the request was out
