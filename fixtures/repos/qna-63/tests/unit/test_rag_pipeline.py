"""
The shared retrieval and generation pipeline (docs/design-rag.md §7).

Ollama, Infinity and Chroma are replaced at the client-module boundary, and
MySQL by a session double that answers the two SELECTs the pipeline makes and
fails the test on any write. The prompt budget uses the real Qwen2.5
tokenizer, and query truncation the real MiniLM tokenizer.

Run with:
    cd tests/unit && pytest test_rag_pipeline.py -v
"""

from __future__ import annotations

import asyncio
from collections import namedtuple
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services.rag import metrics, pipeline
from app.services.rag.clients import chroma, infinity, ollama
from app.services.rag.clients.chroma import QueryHit
from app.services.rag.limiter import Priority, PriorityLimiter
from app.services.rag.pipeline import (
    CollectionGone,
    EmbedError,
    EmbeddingModelUnavailable,
    GenerationBusy,
    GenerationError,
    Mode,
    ModelUnavailable,
    PipelineConfig,
    ProfileNotFound,
    ProfileNotReady,
    PromptTooLong,
    RetrievalError,
)
from app.services.rag.tokenization import model_input_tokens, truncate_query

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
GTE = "Alibaba-NLP/gte-Qwen2-1.5B-instruct"
GTE_INSTRUCTION = "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: "
GUARDRAIL = settings.RAG_DEFAULT_SYSTEM_PROMPT


def cfg(**overrides) -> PipelineConfig:
    base = dict(
        ingestion_profile="sliding-window",
        similarity_threshold=0.6,
        system_prompt=GUARDRAIL,
        generation_model="qwen2.5:1.5b",
    )
    return PipelineConfig(**{**base, **overrides})


def file_hit(i: int, similarity: float, text: str | None = None, **meta) -> QueryHit:
    metadata = {
        "course_id": 1,
        "resource_type": "syllabus",
        "origin": "url",
        "source_url": "https://example.edu/syllabus",
        "snapshot_id": 10,
        "section_path": f"Section {i}",
        "chunk_index": i,
        "vis_start": i * 100,
        "vis_end": i * 100 + 99,
        "content_sha256": f"sha-{i}",
        **meta,
    }
    return QueryHit(
        id=f"c{i}",
        distance=1.0 - similarity,
        document=text if text is not None else f"Syllabus fact number {i}.",
        metadata=metadata,
    )


def qa_hit(question_id: int, window: int, similarity: float) -> QueryHit:
    return QueryHit(
        id=f"qa-{question_id}-{window}",
        distance=1.0 - similarity,
        document=f"Q: question {question_id}\n\nA: the full answer {question_id}",
        metadata={
            "resource_type": "historical_qa",
            "source_url": f"http://localhost:8080/student/questions/{question_id}",
            "section_path": f"question {question_id}",
            "chunk_index": window,
            "content_sha256": f"qa-sha-{question_id}",
            "question_id": question_id,
            "pair_id": f"qa-{question_id}",
            "key_window": window,
        },
    )


# --- doubles -------------------------------------------------------------------


class _Result:
    def __init__(self, row):
        self._row = row

    def scalar_one_or_none(self):
        return self._row


class ReadOnlySession:
    """Answers the profile SELECT and the run lookup; any write fails the test."""

    def __init__(self, store: Store):
        self.store = store

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, statement):
        params = statement.compile().params
        course = next(v for k, v in params.items() if k.startswith("course_id"))
        name = next(v for k, v in params.items() if k.startswith("name"))
        self.store.profile_lookups.append((course, name))
        return _Result(self.store.profiles.get((course, name)))

    async def get(self, model, pk):
        return self.store.runs.get(pk)

    def _write(self, *a, **k):
        raise AssertionError("the pipeline must not write application data")

    add = add_all = delete = merge = flush = commit = _write


class Store:
    def __init__(self):
        self.profiles: dict[tuple[int, str], SimpleNamespace] = {}
        self.runs: dict[int, SimpleNamespace] = {}
        self.profile_lookups: list[tuple[int, str]] = []

    def add_profile(
        self, course_id, name, *, model=MINILM, instruction="", run_id, collection
    ):
        pid = len(self.profiles) + 1
        self.profiles[(course_id, name)] = SimpleNamespace(
            id=pid,
            course_id=course_id,
            name=name,
            embedding_model=model,
            query_instruction=instruction,
            active_run_id=run_id,
        )
        if run_id is not None:
            self.runs[run_id] = SimpleNamespace(id=run_id, collection_name=collection)


class Services:
    def __init__(self):
        self.pulled = {"qwen2.5:1.5b", "qwen2.5:3b"}
        self.served = [MINILM, GTE]
        self.collections: dict[str, list[QueryHit]] = {}
        self.reply = ollama.ChatResult(
            content="You get 3 slip days.",
            done_reason="stop",
            prompt_eval_count=200,
            eval_count=7,
            load_duration_ms=0,
        )
        self.fail: dict[str, Exception] = {}
        self.calls: dict[str, list] = {
            "tags": [],
            "models": [],
            "embed": [],
            "query": [],
            "chat": [],
        }

    def _maybe_fail(self, op):
        if op in self.fail:
            raise self.fail[op]

    async def is_model_pulled(self, model, *, timeout):
        self.calls["tags"].append((model, timeout))
        self._maybe_fail("tags")
        return model in self.pulled

    async def list_models(self, *, timeout):
        self.calls["models"].append(timeout)
        self._maybe_fail("models")
        return list(self.served)

    async def embed(self, model, texts, *, timeout):
        self.calls["embed"].append((model, list(texts), timeout))
        self._maybe_fail("embed")
        return [[0.1, 0.2, 0.3] for _ in texts]

    async def query(self, name, embedding, *, n_results, timeout):
        self.calls["query"].append((name, n_results, timeout))
        self._maybe_fail("query")
        if name not in self.collections:
            raise chroma.CollectionNotFound("query: collection not found")
        return list(self.collections[name])[:n_results]

    async def chat(self, model, system_prompt, user_message, *, timeout):
        self.calls["chat"].append(
            {
                "model": model,
                "system": system_prompt,
                "user": user_message,
                "timeout": timeout,
            }
        )
        self._maybe_fail("chat")
        return self.reply


class RecordingLimiter(PriorityLimiter):
    def __init__(self):
        super().__init__()
        self.acquired: list[Priority] = []

    async def _acquire(self, priority, timeout):
        await super()._acquire(priority, timeout)
        self.acquired.append(priority)


@pytest.fixture
def env(monkeypatch):
    store, services, limiter = Store(), Services(), RecordingLimiter()
    store.add_profile(1, "sliding-window", run_id=11, collection="qna_p1_r11")
    services.collections["qna_p1_r11"] = []

    monkeypatch.setattr(pipeline, "AsyncSessionLocal", lambda: ReadOnlySession(store))
    monkeypatch.setattr(pipeline, "heavy_work", limiter)
    monkeypatch.setattr(ollama, "is_model_pulled", services.is_model_pulled)
    monkeypatch.setattr(ollama, "chat", services.chat)
    monkeypatch.setattr(infinity, "list_models", services.list_models)
    monkeypatch.setattr(infinity, "embed", services.embed)
    monkeypatch.setattr(chroma, "query", services.query)
    for name in ("create_collection", "add", "drop_collection"):
        monkeypatch.setattr(chroma, name, _forbidden(name))
    return SimpleNamespace(store=store, services=services, limiter=limiter)


def _forbidden(name):
    async def call(*a, **k):
        raise AssertionError(f"the pipeline must not call chroma.{name}")

    return call


async def run(
    env_, question="How many slip days do I get?", mode=Mode.COMPARE, course=1, **c
):
    return await pipeline.answer(course, question, cfg(**c), mode)


# --- matched / unmatched / empty -----------------------------------------------


async def test_matched_question_generates_from_qualifying_context(env):
    env.services.collections["qna_p1_r11"] = [
        file_hit(1, 0.82, "Each student has 3 slip days."),
        file_hit(2, 0.70, "Late work loses 10% per day."),
        file_hit(3, 0.41, "Office hours are on Tuesday."),
    ]
    result = await run(env)

    assert result.matched is True
    assert result.answer == "You get 3 slip days."
    # Candidates include the below-threshold entry, with raw scores, in order.
    assert [c.id for c in result.candidates] == ["c1", "c2", "c3"]
    assert [round(c.similarity_score, 2) for c in result.candidates] == [
        0.82,
        0.70,
        0.41,
    ]
    # Only qualifying candidates become context (and citations).
    assert [c.id for c in result.context] == ["c1", "c2"]

    [chat] = env.services.calls["chat"]
    assert chat["model"] == "qwen2.5:1.5b"
    assert chat["system"] == GUARDRAIL  # literal, separate from the user message
    assert chat["user"].startswith("<context>\n<syllabus ")
    assert "Each student has 3 slip days." in chat["user"]
    assert "Office hours" not in chat["user"]
    assert chat["user"].endswith("<question>How many slip days do I get?</question>")
    assert chat["timeout"] == settings.OLLAMA_TIMEOUT_S

    assert env.limiter.acquired == [Priority.COMPARE]
    assert not env.limiter.held
    assert result.prompt_tokens is not None and result.prompt_tokens <= 4096 - 300 - 64
    m = result.metrics
    assert all(
        isinstance(v, int) and v >= 0
        for v in (m.embedding_time_ms, m.retrieval_time_ms, m.generation_time_ms)
    )
    assert 0.0 <= m.cpu_percent <= 100.0
    assert (result.run_id, result.collection_name) == (11, "qna_p1_r11")


async def test_below_threshold_is_unmatched_and_never_generates(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.55), file_hit(2, 0.30)]
    result = await run(env)

    assert result.matched is False
    assert result.answer is None
    assert result.context == []
    assert [c.id for c in result.candidates] == ["c1", "c2"]  # still reported
    assert result.metrics.generation_time_ms == 0
    assert env.services.calls["chat"] == []
    assert env.limiter.acquired == []  # an unmatched question never takes the limiter


async def test_score_equal_to_threshold_matches(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.6)]
    hit = env.services.collections["qna_p1_r11"][0]
    result = await run(env, similarity_threshold=1.0 - hit.distance)
    assert result.matched is True


async def test_empty_collection_is_unmatched_with_no_candidates(env):
    result = await run(env)
    assert (result.matched, result.candidates, result.answer) == (False, [], None)
    assert env.services.calls["chat"] == []
    # The generation-model check still ran first (§7 step 0).
    assert env.services.calls["tags"] == [
        ("qwen2.5:1.5b", settings.OLLAMA_TAGS_TIMEOUT_S)
    ]


async def test_each_service_call_uses_its_own_bound(env):
    # §10.3: the model listing no longer shares the embedding's timeout.
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]
    await run(env)
    calls = env.services.calls
    assert calls["tags"] == [("qwen2.5:1.5b", settings.OLLAMA_TAGS_TIMEOUT_S)]
    assert calls["models"] == [settings.INFINITY_MODELS_TIMEOUT_S]
    assert [c[2] for c in calls["embed"]] == [settings.INFINITY_TIMEOUT_S]
    assert [c[2] for c in calls["query"]] == [settings.CHROMA_TIMEOUT_S]
    assert [c["timeout"] for c in calls["chat"]] == [settings.OLLAMA_TIMEOUT_S]
    assert settings.INFINITY_MODELS_TIMEOUT_S < settings.INFINITY_TIMEOUT_S


async def test_negative_similarity_is_reported_raw(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, -0.25)]
    result = await run(env, similarity_threshold=0.0)
    assert result.candidates[0].similarity_score == pytest.approx(-0.25)
    assert result.matched is False


async def test_empty_and_length_limited_generation_are_flagged(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]
    env.services.reply = ollama.ChatResult("  \n", "stop", 10, 1, 0)
    result = await run(env)
    assert (result.answer, result.empty_output) == ("", True)

    env.services.reply = ollama.ChatResult("partial", "length", 10, 300, 0)
    result = await run(env)
    assert (result.answer, result.generation_truncated) == ("partial", True)


async def test_live_mode_uses_live_priority_and_timeout(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]
    await run(env, mode=Mode.LIVE)
    assert env.limiter.acquired == [Priority.LIVE]
    assert env.services.calls["chat"][0]["timeout"] == settings.LIVE_OLLAMA_TIMEOUT_S


# --- profiles and isolation ----------------------------------------------------


async def test_profile_isolation_by_course_name_model_and_collection(env):
    s = env.store
    s.add_profile(
        1,
        "embedding-alt",
        model=GTE,
        instruction=GTE_INSTRUCTION,
        run_id=12,
        collection="qna_p2_r12",
    )
    s.add_profile(2, "sliding-window", run_id=21, collection="qna_p3_r21")
    env.services.collections["qna_p2_r12"] = [file_hit(1, 0.9)]
    env.services.collections["qna_p3_r21"] = []

    await run(env, course=1, ingestion_profile="embedding-alt")
    model, [text], _ = env.services.calls["embed"][-1]
    assert model == GTE
    assert text == GTE_INSTRUCTION + "How many slip days do I get?"
    assert env.services.calls["query"][-1][0] == "qna_p2_r12"

    result = await run(env, course=2, ingestion_profile="sliding-window")
    assert env.services.calls["embed"][-1][0] == MINILM
    assert env.services.calls["embed"][-1][1] == ["How many slip days do I get?"]
    assert env.services.calls["query"][-1][0] == "qna_p3_r21"
    assert result.candidates == []  # course 1's content is unreachable from course 2

    # The lookup is scoped by course and name, so another course's profile
    # of the same name is never found.
    with pytest.raises(ProfileNotFound):
        await run(env, course=3, ingestion_profile="sliding-window")
    assert (3, "sliding-window") in s.profile_lookups


async def test_profile_without_a_successful_run_is_not_ready(env):
    env.store.add_profile(1, "type-tailored", run_id=None, collection=None)
    with pytest.raises(ProfileNotReady):
        await run(env, ingestion_profile="type-tailored")
    assert env.services.calls["embed"] == []


# --- ranking, collapsing, de-duplication ----------------------------------------


async def test_qa_key_windows_collapse_to_one_pair_with_its_best_score(env):
    env.services.collections["qna_p1_r11"] = [
        qa_hit(7, 1, 0.71),
        qa_hit(7, 0, 0.88),
        file_hit(1, 0.80),
        qa_hit(8, 0, 0.65),
    ]
    result = await run(env)
    ids = [c.id for c in result.candidates]
    assert ids == ["qa-7-0", "c1", "qa-8-0"]
    assert result.candidates[0].text == "Q: question 7\n\nA: the full answer 7"
    assert env.services.calls["query"][0][1] == settings.RAG_TOP_K * 2


async def test_candidates_are_capped_at_top_k(env, monkeypatch):
    monkeypatch.setattr(settings, "RAG_TOP_K", 3)
    env.services.collections["qna_p1_r11"] = [
        file_hit(i, 0.9 - i / 100) for i in range(6)
    ]
    result = await run(env)
    assert len(result.candidates) == 3
    assert env.services.calls["query"][0][1] == 6


async def test_context_is_deduplicated_by_citation_target_then_content(env):
    env.services.collections["qna_p1_r11"] = [
        file_hit(1, 0.90),
        # Same citation target as c1 (same snapshot and visible-text range).
        file_hit(2, 0.85, vis_start=100, vis_end=199),
        # Different target, identical content.
        file_hit(3, 0.80, content_sha256="sha-1"),
        file_hit(4, 0.75),
    ]
    result = await run(env)
    assert [c.id for c in result.context] == ["c1", "c4"]
    assert len(result.candidates) == 4  # retrieval itself isn't de-duplicated


# --- prompt budget --------------------------------------------------------------


async def test_oversized_source_is_skipped_and_the_next_one_used(env, monkeypatch):
    monkeypatch.setattr(settings, "RAG_CONTEXT_MAX_TOKENS", 120)
    env.services.collections["qna_p1_r11"] = [
        file_hit(1, 0.9, "slip days " * 200),
        file_hit(2, 0.8, "Each student has 3 slip days."),
    ]
    result = await run(env)
    assert [c.id for c in result.context] == ["c2"]
    assert "slip days slip days" not in env.services.calls["chat"][0]["user"]


async def test_matched_question_with_no_fitting_source_fails_without_generating(
    env, monkeypatch
):
    monkeypatch.setattr(settings, "RAG_CONTEXT_MAX_TOKENS", 40)
    env.services.collections["qna_p1_r11"] = [
        file_hit(1, 0.9, "long policy text " * 50)
    ]
    with pytest.raises(PromptTooLong) as info:
        await run(env)
    assert info.value.reason == "no_source_fits"
    assert info.value.code == "prompt_too_long"
    assert env.services.calls["chat"] == []
    assert env.limiter.acquired == []


async def test_fixed_parts_too_long_fail_before_any_retrieval(env):
    with pytest.raises(PromptTooLong) as info:
        await run(env, system_prompt="Be precise. " * 2000)
    assert info.value.reason == "fixed_parts"
    assert env.services.calls["embed"] == [] and env.services.calls["query"] == []
    assert env.store.profile_lookups == []


async def test_long_question_is_truncated_for_embedding_but_sent_whole(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]
    question = "Can I use slip days on the final project? " * 60
    result = await run(env, question=question)
    _, [embedded], _ = env.services.calls["embed"][0]
    assert result.query_truncated is True
    assert question.startswith(embedded) and len(embedded) < len(question)
    assert model_input_tokens(MINILM, "", embedded) <= 256
    assert "<question>" + question.strip() in env.services.calls["chat"][0]["user"]


# --- service failures -----------------------------------------------------------


async def test_unpulled_generation_model_fails_first_matched_or_not(env):
    for hits in ([], [file_hit(1, 0.9)]):
        env.services.collections["qna_p1_r11"] = hits
        with pytest.raises(ModelUnavailable) as info:
            await run(env, generation_model="qwen2.5:7b")
        assert info.value.code == "model_unavailable"
    assert env.services.calls["embed"] == []
    assert env.store.profile_lookups == []


@pytest.mark.parametrize(
    ("op", "error", "expected", "code"),
    [
        ("tags", ollama.OllamaError("down"), GenerationError, "ollama_error"),
        ("models", infinity.InfinityError("down"), EmbedError, "embed_error"),
        ("embed", infinity.InfinityError("timeout"), EmbedError, "embed_error"),
        ("query", chroma.CollectionNotFound("gone"), CollectionGone, "collection_gone"),
        ("query", chroma.ChromaError("down"), RetrievalError, "chroma_error"),
        ("chat", ollama.OllamaTimeout("slow"), GenerationError, "ollama_error"),
        ("chat", ollama.OllamaError("500"), GenerationError, "ollama_error"),
        ("chat", ollama.ModelNotPulled("404"), ModelUnavailable, "model_unavailable"),
    ],
)
async def test_service_failures_map_to_pipeline_errors(env, op, error, expected, code):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]
    env.services.fail[op] = error
    with pytest.raises(expected) as info:
        await run(env)
    assert info.value.code == code
    assert not env.limiter.held  # a failed generation releases the slot


async def test_embedding_model_not_served_is_reported_as_such(env):
    env.services.served = [GTE]
    with pytest.raises(EmbeddingModelUnavailable) as info:
        await run(env)
    assert info.value.code == "embed_error"
    assert env.services.calls["embed"] == []


async def test_run_whose_collection_was_dropped_is_collection_gone(env):
    env.store.runs[11].collection_name = None
    with pytest.raises(CollectionGone):
        await run(env)
    assert env.services.calls["query"] == []


async def test_limiter_wait_over_bound_is_busy(env, monkeypatch):
    monkeypatch.setattr(settings, "COMPARE_LIMITER_WAIT_S", 0.05)
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]
    async with env.limiter.hold(Priority.LIVE, timeout=1):
        with pytest.raises(GenerationBusy) as info:
            await run(env)
    assert info.value.code == "busy"
    assert env.services.calls["chat"] == []


async def test_waiting_compare_generation_reports_its_limiter_wait(env):
    env.services.collections["qna_p1_r11"] = [file_hit(1, 0.9)]

    async def occupy():
        async with env.limiter.hold(Priority.LIVE, timeout=1):
            await asyncio.sleep(0.1)

    holder = asyncio.create_task(occupy())
    await asyncio.sleep(0)
    result = await run(env)
    await holder
    assert result.limiter_wait_ms >= 50
    # Generation time excludes the wait (§10.3).
    assert result.metrics.generation_time_ms < result.limiter_wait_ms


# --- helpers --------------------------------------------------------------------


def test_truncate_query_keeps_short_text_and_cuts_long_text_to_fit():
    assert truncate_query(MINILM, "short question") == ("short question", False)
    text = "slip days and late policy " * 200
    cut, truncated = truncate_query(MINILM, text)
    assert truncated and text.startswith(cut)
    assert model_input_tokens(MINILM, "", cut) <= 256


def test_cpu_percent_between_snapshots():
    T = namedtuple("T", "user nice system idle iowait guest guest_nice")
    before = T(100, 0, 50, 800, 50, 5, 0)
    after = T(130, 0, 70, 830, 70, 9, 0)
    # 50 busy of 100 total; counting guest time (already inside user) would give 48.1.
    assert metrics.cpu_percent_between(before, after) == 50.0
    assert metrics.cpu_percent_between(after, after) == 0.0
