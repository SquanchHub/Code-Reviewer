"""
Unit tests for the Ollama generation client (docs/design-rag.md §7.2, §6.8).

Request and response handling use an httpx.MockTransport. The timeout tests
use a real local TCP server that never finishes its response, so they observe
the connection actually being closed, as Ollama would. No Docker stack is
needed.

Run with:
    cd tests/unit && pytest test_rag_ollama_client.py -v
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time

import httpx
import pytest

from app.config import settings
from app.services.rag.clients import ollama
from app.services.rag.clients.ollama import ModelNotPulled, OllamaError, OllamaTimeout
from app.services.rag.limiter import Priority, PriorityLimiter

MODEL = "qwen2.5:1.5b"

CHAT_OK = {
    "model": MODEL,
    "message": {"role": "assistant", "content": "Slip days: 3 per project."},
    "done": True,
    "done_reason": "stop",
    "total_duration": 900_000_000,
    "load_duration": 250_000_000,
    "prompt_eval_count": 412,
    "eval_count": 17,
}


def _transport(handler):
    return httpx.MockTransport(handler)


def _chat_response(**overrides):
    return lambda request: httpx.Response(200, json={**CHAT_OK, **overrides})


# --- chat: request and response handling ----------------------------------


async def test_chat_sends_fixed_options_and_two_messages():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=CHAT_OK)

    await ollama.chat(
        MODEL, "SYSTEM", "<context></context>", timeout=5, transport=_transport(handler)
    )
    assert seen["method"] == "POST"
    assert seen["path"] == "/api/chat"
    assert seen["body"] == {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "SYSTEM"},
            {"role": "user", "content": "<context></context>"},
        ],
        "stream": False,
        "options": {
            "temperature": 0,
            "seed": settings.RAG_SEED,
            "num_predict": settings.RAG_NUM_PREDICT,
            "num_ctx": settings.RAG_NUM_CTX,
        },
    }


async def test_chat_returns_content_and_counters():
    result = await ollama.chat(
        MODEL, "s", "u", timeout=5, transport=_transport(_chat_response())
    )
    assert result.content == "Slip days: 3 per project."
    assert result.done_reason == "stop"
    assert result.truncated is False
    assert result.prompt_eval_count == 412
    assert result.eval_count == 17
    assert result.load_duration_ms == 250


async def test_chat_length_stop_is_truncated():
    result = await ollama.chat(
        MODEL,
        "s",
        "u",
        timeout=5,
        transport=_transport(_chat_response(done_reason="length")),
    )
    assert result.truncated is True


async def test_chat_returns_whitespace_output_verbatim():
    # Empty output is the pipeline's decision (§7 step 6), not the client's.
    result = await ollama.chat(
        MODEL,
        "s",
        "u",
        timeout=5,
        transport=_transport(
            _chat_response(message={"role": "assistant", "content": "  \n"})
        ),
    )
    assert result.content == "  \n"


async def test_chat_missing_counters_are_none():
    body = {
        k: v
        for k, v in CHAT_OK.items()
        if k not in ("prompt_eval_count", "load_duration", "done_reason")
    }
    result = await ollama.chat(
        MODEL,
        "s",
        "u",
        timeout=5,
        transport=_transport(lambda r: httpx.Response(200, json=body)),
    )
    assert result.prompt_eval_count is None
    assert result.load_duration_ms is None
    assert result.done_reason is None


async def test_chat_404_raises_model_not_pulled():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            404, json={"error": 'model "qwen2.5:7b" not found, try pulling it first'}
        )

    with pytest.raises(ModelNotPulled):
        await ollama.chat(
            "qwen2.5:7b", "s", "u", timeout=5, transport=_transport(handler)
        )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": "boom"}),
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=[1, 2]),
        httpx.Response(200, json={**CHAT_OK, "message": None}),
        httpx.Response(200, json={**CHAT_OK, "message": {"role": "assistant"}}),
        httpx.Response(200, json={**CHAT_OK, "done": False}),
    ],
    ids=["http-500", "not-json", "not-object", "no-message", "no-content", "not-done"],
)
async def test_chat_bad_responses_raise_ollama_error(response):
    with pytest.raises(OllamaError) as info:
        await ollama.chat(
            MODEL, "s", "u", timeout=5, transport=_transport(lambda r: response)
        )
    assert not isinstance(info.value, (ModelNotPulled, OllamaTimeout))


async def test_chat_error_does_not_echo_ollama_error_text():
    leak = "student question text echoed back"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": leak})

    with pytest.raises(OllamaError) as info:
        await ollama.chat(MODEL, "s", leak, timeout=5, transport=_transport(handler))
    assert leak not in str(info.value)


async def test_chat_connection_refused_is_ollama_error_not_timeout():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(OllamaError) as info:
        await ollama.chat(MODEL, "s", "u", timeout=5, transport=_transport(handler))
    assert not isinstance(info.value, OllamaTimeout)


# --- tags: the model check of §7 step 0 -----------------------------------


def _tags(*names):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200, json={"models": [{"name": n, "model": n} for n in names]}
        )

    return _transport(handler)


async def test_list_models_returns_names():
    assert await ollama.list_models(
        timeout=5, transport=_tags(MODEL, "llama3.2:latest")
    ) == [
        MODEL,
        "llama3.2:latest",
    ]


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("qwen2.5:1.5b", True),
        ("qwen2.5:3b", False),  # another tag of the same family is not a fallback
        ("qwen2.5", False),  # means qwen2.5:latest, which isn't pulled
        ("llama3.2", True),  # matches llama3.2:latest
        ("llama3.2:latest", True),
    ],
)
async def test_is_model_pulled_matches_exact_tag(model, expected):
    transport = _tags("qwen2.5:1.5b", "llama3.2:latest")
    assert (
        await ollama.is_model_pulled(model, timeout=5, transport=transport) is expected
    )


@pytest.mark.parametrize(
    "response",
    [httpx.Response(503), httpx.Response(200, json={"unexpected": True})],
    ids=["http-503", "no-models"],
)
async def test_list_models_failure_raises_ollama_error(response):
    with pytest.raises(OllamaError):
        await ollama.list_models(timeout=5, transport=_transport(lambda r: response))


# --- total-time bound and cancellation (§6.8, §16) -------------------------


class _StallingServer:
    """Accepts a request and never completes the response.

    With `trickle`, it sends headers and then one body byte every 50 ms, so
    httpx's per-read timeout never fires and only a total bound can stop it.
    `disconnected` is set when the client closes the connection.
    """

    def __init__(self, *, trickle: bool) -> None:
        self.trickle = trickle
        self.disconnected = asyncio.Event()
        self._server: asyncio.Server | None = None

    async def __aenter__(self) -> str:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}"

    async def __aexit__(self, *exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        drip = None
        try:
            await reader.readuntil(b"\r\n\r\n")
            if self.trickle:
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Transfer-Encoding: chunked\r\n\r\n"
                )
                drip = asyncio.create_task(self._drip(writer))
            await reader.read()  # returns b"" once the client hangs up
            self.disconnected.set()
        finally:
            if drip:
                drip.cancel()
            writer.close()

    @staticmethod
    async def _drip(writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError):
            while True:
                writer.write(b"1\r\n \r\n")
                await writer.drain()
                await asyncio.sleep(0.05)


async def test_trickling_response_is_cut_off_at_total_timeout(monkeypatch):
    trickling = _StallingServer(trickle=True)
    async with trickling as url:
        monkeypatch.setattr(settings, "OLLAMA_URL", url)
        started = time.monotonic()
        with pytest.raises(OllamaTimeout):
            await ollama.chat(MODEL, "s", "u", timeout=0.3)
        elapsed = time.monotonic() - started
        assert 0.3 <= elapsed < 1.5
        await asyncio.wait_for(trickling.disconnected.wait(), 2)


async def test_timeout_closes_connection_before_limiter_slot_passes(monkeypatch):
    events: list[str] = []

    class RecordingTransport(httpx.AsyncHTTPTransport):
        async def __aexit__(self, *exc) -> None:
            await super().__aexit__(*exc)
            events.append("connection closed")

    limiter = PriorityLimiter()
    first_holding = asyncio.Event()

    async def live_generation() -> None:
        async with limiter.hold(Priority.LIVE, timeout=1):
            first_holding.set()
            with pytest.raises(OllamaTimeout):
                await ollama.chat(
                    MODEL, "s", "u", timeout=0.3, transport=RecordingTransport()
                )

    async def waiting_compare() -> None:
        await first_holding.wait()
        async with limiter.hold(Priority.COMPARE, timeout=5):
            events.append("slot passed")

    async with _StallingServer(trickle=False) as url:
        monkeypatch.setattr(settings, "OLLAMA_URL", url)
        await asyncio.gather(live_generation(), waiting_compare())

    assert events == ["connection closed", "slot passed"]


async def test_timeout_hangs_up_on_ollama(monkeypatch):
    stalling = _StallingServer(trickle=False)
    async with stalling as url:
        monkeypatch.setattr(settings, "OLLAMA_URL", url)
        with pytest.raises(OllamaTimeout):
            await ollama.chat(MODEL, "s", "u", timeout=0.3)
        # Ollama stops generating when the connection closes ([VERIFY M13]);
        # here the server must observe the hang-up promptly.
        await asyncio.wait_for(stalling.disconnected.wait(), 2)


async def test_list_models_is_bounded_too(monkeypatch):
    async with _StallingServer(trickle=False) as url:
        monkeypatch.setattr(settings, "OLLAMA_URL", url)
        with pytest.raises(OllamaTimeout):
            await ollama.list_models(timeout=0.2)
