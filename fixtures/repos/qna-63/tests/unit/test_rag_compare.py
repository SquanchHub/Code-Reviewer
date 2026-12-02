"""
POST …/rag/compare, the T6 fixed contract (docs/design-rag.md §10).

`pipeline.answer` is replaced at the router boundary, so these tests cover
the route alone: the exact request and response shapes, that every request
field reaches the pipeline as sent (no live-default substitution), the error
mapping of §10.2, the overall deadline, and staff-only access. The pipeline's
own behaviour is in test_rag_pipeline.py; the live-stack version of this is
tests/integration/test_rag_compare.py.

The timing-budget tests at the end are the exception: they run the real
pipeline behind the route, with slow service doubles, to check that each
call's own timeout (503) fires before the outer deadline (504) (§10.3).

Run with:
    cd tests/unit && pytest test_rag_compare.py -v
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common.dependencies import get_current_user
from app.common.exceptions import register_exception_handlers
from app.config import Settings, settings
from app.database import get_db
from app.routers import rag as rag_router
from app.services.rag import pipeline
from app.services.rag.clients import chroma, infinity, ollama
from app.services.rag.limiter import PriorityLimiter
from app.services.rag.pipeline import Candidate, Metrics, PipelineResult
from test_rag_pipeline import ReadOnlySession, Services, Store, file_hit

URL = "/api/courses/3/rag/compare"
BODY = {
    "question": "How many slip days does each student get?",
    "ingestion_profile": "type-tailored",
    "similarity_threshold": 0.73,
    "system_prompt": "Answer in exactly one sentence. This is not the live default.",
    "generation_model": "qwen2.5:3b",
}
TOP_KEYS = {"matched", "retrieved_chunks", "answer", "metrics"}
CHUNK_KEYS = {"resource_type", "source_url", "similarity_score", "text"}
METRIC_KEYS = {"embedding_time_ms", "retrieval_time_ms", "generation_time_ms", "cpu_percent"}

ADMIN = SimpleNamespace(
    id="u-admin", display_name="Admin", username="admin", netid=None, role="ADMIN"
)


def candidate(i: int, score: float, resource_type: str = "syllabus") -> Candidate:
    path = "eval/sample_data/web/syllabus.html"
    return Candidate(
        id=f"c{i}",
        resource_type=resource_type,
        source_url=f"http://localhost:8080/api/courses/3/rag/resources/7/files/{path}",
        similarity_score=score,
        text=f"chunk {i}",
        metadata={"run_id": 99, "content_sha256": f"sha-{i}", "snapshot_id": 4},
    )


def result(*, matched: bool, answer: str | None, candidates=None) -> PipelineResult:
    cands = candidates if candidates is not None else [candidate(1, 0.81), candidate(2, 0.12)]
    return PipelineResult(
        matched=matched,
        candidates=cands,
        context=cands[:1] if matched else [],
        answer=answer,
        metrics=Metrics(
            embedding_time_ms=12,
            retrieval_time_ms=3,
            generation_time_ms=900 if matched else 0,
            cpu_percent=41.5,
        ),
        profile_id=1,
        profile_name="type-tailored",
        embedding_model="sentence-transformers/all-MiniLM-L6-v2",
        run_id=99,
        collection_name="rag_c3_p1_r99",
        top_similarity=cands[0].similarity_score if cands else None,
        limiter_wait_ms=250,
        prompt_tokens=420,
        diagnostics={"ollama_load_ms": 10},
    )


class SessionDouble:
    """The request's session: compare must close it before the pipeline runs."""

    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True


@pytest.fixture
def calls(monkeypatch):
    """Each call's (course_id, question, cfg, mode); the reply is set per test."""
    state = SimpleNamespace(
        calls=[], reply=result(matched=True, answer="Two slip days."), db=SessionDouble(),
        closed_before_pipeline=[],
    )

    async def answer(course_id, question, cfg, mode):
        state.calls.append((course_id, question, cfg, mode))
        state.closed_before_pipeline.append(state.db.closed)
        if isinstance(state.reply, BaseException):
            raise state.reply
        if callable(state.reply):
            return await state.reply()
        return state.reply

    monkeypatch.setattr(rag_router.pipeline, "answer", answer)
    return state


@pytest.fixture
def client(calls, monkeypatch):
    async def get_course(db, course_id):
        return SimpleNamespace(id=course_id)

    monkeypatch.setattr(rag_router.qa_service, "get_course", get_course)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(rag_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    app.dependency_overrides[get_db] = lambda: calls.db
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def post(client, body=None, **kw):
    async with client:
        return await client.post(URL, json=BODY if body is None else body, **kw)


# --- contract -------------------------------------------------------------------


async def test_matched_response_has_exactly_the_contract_keys(client, calls):
    r = await post(client)
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out) == TOP_KEYS
    assert out["matched"] is True and out["answer"] == "Two slip days."
    assert all(set(c) == CHUNK_KEYS for c in out["retrieved_chunks"])
    assert set(out["metrics"]) == METRIC_KEYS
    assert out["metrics"] == {"embedding_time_ms": 12, "retrieval_time_ms": 3,
                              "generation_time_ms": 900, "cpu_percent": 41.5}  # fmt: skip
    # Diagnostics stay out of the response (§10).
    for leak in ("run_id", "limiter_wait", "prompt_tokens", "rag_c3_p1_r99", "sha-1", "ollama_load"):
        assert leak not in r.text


async def test_retrieved_chunks_are_all_candidates_in_rank_order_below_threshold_included(client, calls):
    out = (await post(client)).json()
    assert [c["similarity_score"] for c in out["retrieved_chunks"]] == [0.81, 0.12]
    first = out["retrieved_chunks"][0]
    assert first["resource_type"] == "syllabus" and first["text"] == "chunk 1"
    assert "eval/sample_data/web/syllabus.html" in first["source_url"]


async def test_unmatched_returns_null_answer_and_zero_generation_time(client, calls):
    calls.reply = result(matched=False, answer=None)
    out = (await post(client)).json()
    assert out["matched"] is False and out["answer"] is None
    assert out["metrics"]["generation_time_ms"] == 0
    assert len(out["retrieved_chunks"]) == 2  # still listed (§10.1)


async def test_empty_collection_is_unmatched_with_no_chunks(client, calls):
    calls.reply = result(matched=False, answer=None, candidates=[])
    r = await post(client)
    assert r.status_code == 200
    assert r.json()["retrieved_chunks"] == [] and r.json()["answer"] is None


async def test_empty_generation_is_an_empty_string_not_null(client, calls):
    calls.reply = result(matched=True, answer="")
    out = (await post(client)).json()
    assert out["matched"] is True and out["answer"] == ""


async def test_negative_similarity_is_reported_raw(client, calls):
    calls.reply = result(matched=False, answer=None, candidates=[candidate(1, -0.07)])
    out = (await post(client)).json()
    assert out["retrieved_chunks"][0]["similarity_score"] == -0.07


async def test_request_fields_reach_the_pipeline_verbatim_in_compare_mode(client, calls):
    await post(client)
    [(course_id, question, cfg, mode)] = calls.calls
    assert course_id == 3 and question == BODY["question"]
    assert mode is pipeline.Mode.COMPARE
    assert cfg == pipeline.PipelineConfig(
        ingestion_profile="type-tailored",
        similarity_threshold=0.73,
        system_prompt=BODY["system_prompt"],
        generation_model="qwen2.5:3b",
    )
    # None of them is a live default.
    assert cfg.system_prompt != settings.RAG_DEFAULT_SYSTEM_PROMPT
    assert cfg.generation_model != settings.RAG_DEFAULT_GENERATION_MODEL
    assert cfg.similarity_threshold != settings.RAG_DEFAULT_THRESHOLD


async def test_request_session_is_closed_before_the_pipeline_runs(client, calls):
    # No transaction or pooled connection may stay open while Ollama runs (§7).
    assert (await post(client)).status_code == 200
    assert calls.closed_before_pipeline == [True]


# --- request validation ---------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"similarity_threshold": 1.01},
        {"similarity_threshold": -0.1},
        {"similarity_threshold": "0.5"},
        {"similarity_threshold": True},
        {"question": ""},
        {"question": "x" * 10_001},
        {"system_prompt": ""},
        {"system_prompt": "x" * 10_001},
        {"generation_model": ""},
        {"ingestion_profile": ""},
        {"top_k": 3},
        {"embedding_model": "BAAI/bge-small-en-v1.5"},  # ingestion-time, never per request
    ],
)
async def test_invalid_bodies_are_422_and_never_reach_the_pipeline(client, calls, change):
    r = await post(client, {**BODY, **change})
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "VALIDATION_ERROR"
    assert calls.calls == []


@pytest.mark.parametrize("field", sorted(BODY))
async def test_every_field_is_required(client, calls, field):
    r = await post(client, {k: v for k, v in BODY.items() if k != field})
    assert r.status_code == 422 and calls.calls == []


async def test_threshold_bounds_are_inclusive_and_integers_accepted(client, calls):
    async with client:
        for value in (0, 1, 0.0, 1.0):
            r = await client.post(URL, json={**BODY, "similarity_threshold": value})
            assert r.status_code == 200, r.text
    assert [c[2].similarity_threshold for c in calls.calls] == [0, 1, 0, 1]


async def test_rejected_input_is_not_echoed(client, calls):
    secret = "<PLACEHOLDER>" + "x" * 10_001
    r = await post(client, {**BODY, "system_prompt": secret})
    assert r.status_code == 422 and "hunter2" not in r.text


# --- errors (§10.2) ---------------------------------------------------------------


@pytest.mark.parametrize(
    "error, status, code",
    [
        (pipeline.ModelUnavailable("qwen2.5:7b"), 422, "MODEL_UNAVAILABLE"),
        (pipeline.PromptTooLong("fixed_parts"), 422, "PROMPT_TOO_LONG"),
        (pipeline.PromptTooLong("no_source_fits"), 422, "PROMPT_TOO_LONG"),
        (pipeline.ProfileNotFound("nope"), 404, "PROFILE_NOT_FOUND"),
        (pipeline.ProfileNotReady("type-tailored"), 409, "PROFILE_NOT_READY"),
        (pipeline.EmbeddingModelUnavailable("m"), 503, "EMBEDDING_MODEL_UNAVAILABLE"),
        (pipeline.CollectionGone("rag_c3"), 503, "COLLECTION_GONE"),
        (pipeline.GenerationBusy("waited 60s"), 503, "BUSY"),
        (pipeline.EmbedError("ConnectError"), 503, "AI_UNAVAILABLE"),
        (pipeline.RetrievalError("ChromaTimeout"), 503, "AI_UNAVAILABLE"),
        (pipeline.GenerationError("OllamaTimeout"), 503, "AI_UNAVAILABLE"),
    ],
)
async def test_pipeline_errors_map_to_the_documented_status(client, calls, error, status, code):
    calls.reply = error
    r = await post(client)
    assert r.status_code == status, r.text
    assert r.json() == {"error": code, "message": r.json()["message"]}
    # Fixed messages: no model name, profile name, collection or exception text.
    for leak in ("qwen2.5:7b", "nope", "rag_c3", "Timeout", "ConnectError", "60s"):
        assert leak not in r.json()["message"]


async def test_overall_deadline_is_504(client, calls, monkeypatch):
    monkeypatch.setattr(settings, "COMPARE_DEADLINE_S", 0.05)
    cancelled = asyncio.Event()

    async def hang():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    calls.reply = hang
    r = await post(client)
    assert r.status_code == 504 and r.json()["error"] == "COMPARE_TIMEOUT"
    assert cancelled.is_set()  # the pipeline was cancelled, not left running


# --- access ------------------------------------------------------------------------


async def test_student_surface_is_403_and_never_reaches_the_pipeline(client, calls):
    r = await post(client, headers={"X-App-Surface": "student"})
    assert r.status_code == 403 and calls.calls == []


async def test_missing_course_is_404_even_for_an_admin(client, calls, monkeypatch):
    from app.common.exceptions import NotFoundError

    async def get_course(db, course_id):
        raise NotFoundError("Course not found")

    monkeypatch.setattr(rag_router.qa_service, "get_course", get_course)
    r = await post(client)
    assert r.status_code == 404 and calls.calls == []


async def test_auth_and_course_are_checked_before_the_body(client, calls):
    r = await post(client, {"bad": True}, headers={"X-App-Surface": "student"})
    assert r.status_code == 403


def test_response_models_forbid_extra_keys():
    from app.schemas.rag import CompareChunk, CompareMetrics, CompareResponse

    for model in (CompareResponse, CompareChunk, CompareMetrics):
        assert model.model_config.get("extra") == "forbid"
    schema = json.dumps(CompareResponse.model_json_schema())
    assert "run_id" not in schema


# --- the timing budget (§10.3, T6 review #1) --------------------------------------
#
# The real router and pipeline, with every service call slowed to just under its
# own bound and generation running into its timeout. Each call's timeout must
# fire (503) before the outer deadline does (504). Times are scaled down by
# SCALE so the test runs in seconds. The "reviewed" budget is the one the T6
# review found: the tags check at 5 s, the Infinity model listing sharing the
# embedding's 10 s, and a 170 s deadline that summed only four calls.

SCALE = 0.03
SLOW = 0.95  # each call takes this share of its own bound
BUDGET_FIELDS = (
    "OLLAMA_TAGS_TIMEOUT_S",
    "INFINITY_MODELS_TIMEOUT_S",
    "INFINITY_TIMEOUT_S",
    "CHROMA_TIMEOUT_S",
    "COMPARE_LIMITER_WAIT_S",
    "OLLAMA_TIMEOUT_S",
    "COMPARE_DEADLINE_S",
)
REVIEWED_BUDGET = dict(
    OLLAMA_TAGS_TIMEOUT_S=5,
    INFINITY_MODELS_TIMEOUT_S=10,  # was INFINITY_TIMEOUT_S, shared with the embedding
    INFINITY_TIMEOUT_S=10,
    CHROMA_TIMEOUT_S=5,
    COMPARE_LIMITER_WAIT_S=60,
    OLLAMA_TIMEOUT_S=90,
    COMPARE_DEADLINE_S=170,
)


class SlowServices(Services):
    """Every call just inside its bound; generation runs out its timeout,
    as the real client does (OllamaTimeout after `timeout` seconds)."""

    async def is_model_pulled(self, model, *, timeout):
        await asyncio.sleep(timeout * SLOW)
        return await super().is_model_pulled(model, timeout=timeout)

    async def list_models(self, *, timeout):
        await asyncio.sleep(timeout * SLOW)
        return await super().list_models(timeout=timeout)

    async def embed(self, model, texts, *, timeout):
        await asyncio.sleep(timeout * SLOW)
        return await super().embed(model, texts, timeout=timeout)

    async def query(self, name, embedding, *, n_results, timeout):
        await asyncio.sleep(timeout * SLOW)
        return await super().query(name, embedding, n_results=n_results, timeout=timeout)

    async def chat(self, model, system_prompt, user_message, *, timeout):
        await asyncio.sleep(timeout)
        raise ollama.OllamaTimeout(f"POST /api/chat: no response within {timeout}s")


class SlowLimiter(PriorityLimiter):
    """The slot is granted just inside the wait bound."""

    async def _acquire(self, priority, timeout):
        await asyncio.sleep(timeout * SLOW)
        await super()._acquire(priority, timeout)


@pytest.fixture
def slow_stack(monkeypatch):
    store, services = Store(), SlowServices()
    store.add_profile(3, "sliding-window", run_id=11, collection="qna_p1_r11")
    services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]  # matched, so it generates
    monkeypatch.setattr(pipeline, "AsyncSessionLocal", lambda: ReadOnlySession(store))
    monkeypatch.setattr(pipeline, "heavy_work", SlowLimiter())
    monkeypatch.setattr(ollama, "is_model_pulled", services.is_model_pulled)
    monkeypatch.setattr(ollama, "chat", services.chat)
    monkeypatch.setattr(infinity, "list_models", services.list_models)
    monkeypatch.setattr(infinity, "embed", services.embed)
    monkeypatch.setattr(chroma, "query", services.query)

    async def get_course(db, course_id):
        return SimpleNamespace(id=course_id)

    monkeypatch.setattr(rag_router.qa_service, "get_course", get_course)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(rag_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    app.dependency_overrides[get_db] = SessionDouble
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _budget(values: dict, monkeypatch) -> float:
    for name in BUDGET_FIELDS:
        monkeypatch.setattr(settings, name, values[name] * SCALE)
    return values["COMPARE_DEADLINE_S"] * SCALE


@pytest.mark.parametrize(
    "budget, status, code",
    [
        (REVIEWED_BUDGET, 504, "COMPARE_TIMEOUT"),
        ({f: getattr(Settings(_env_file=None), f) for f in BUDGET_FIELDS}, 503, "AI_UNAVAILABLE"),
    ],
    ids=["reviewed-budget-hits-the-outer-deadline", "corrected-budget-reports-the-generation-timeout"],
)
async def test_slow_in_bounds_calls_get_their_own_503_not_the_outer_504(
    slow_stack, monkeypatch, budget, status, code
):
    deadline = _budget(budget, monkeypatch)
    started = asyncio.get_running_loop().time()
    async with slow_stack:
        r = await slow_stack.post(URL, json={**BODY, "ingestion_profile": "sliding-window",
                                             "similarity_threshold": 0.6, "generation_model": "qwen2.5:1.5b"})  # fmt: skip
    elapsed = asyncio.get_running_loop().time() - started
    assert (r.status_code, r.json()["error"]) == (status, code), r.text
    if status == 503:
        assert elapsed < deadline  # generation's own timeout answered first


def test_the_reviewed_budget_is_refused_at_startup():
    with pytest.raises(ValueError, match="COMPARE_DEADLINE_S"):
        Settings(_env_file=None, **REVIEWED_BUDGET)
