"""
The retrieval and generation pipeline shared by live answers and /rag/compare
(docs/design-rag.md §7).

    answer(course_id, question, cfg, mode) -> PipelineResult

Steps (§7): 0 generation model pulled, fixed prompt parts fit → 1 resolve the
course's profile → 2 embed the query with the profile's own model → 3 query
the profile's active collection, collapse Q&A key windows, keep the top
RAG_TOP_K → 4 gate on the threshold → 5 select the context → 6 generate under
the heavy-work limiter → 7 metrics.

**No application-data writes.** MySQL is only read, in short sessions that are
closed before any service call, so no transaction is open while Ollama runs.
Chroma is only queried through `get_collection`; nothing is created, added or
deleted. Posting, attempts and citations belong to the callers (§6.5, §10).

Errors are PipelineError subclasses. `code` is the live attempt's error_code
(§6.5); the compare route maps the class to its status (§10.2):

    ModelUnavailable 422 · PromptTooLong 422 · ProfileNotFound 404 ·
    ProfileNotReady 409 · EmbeddingModelUnavailable 503 · CollectionGone 503 ·
    EmbedError / RetrievalError / GenerationError / GenerationBusy 503

The overall COMPARE_DEADLINE_S (504) and AI_ATTEMPT_TIMEOUT_S bounds wrap this
call in its callers.
"""

from __future__ import annotations

import enum
import time
from dataclasses import dataclass, field
from typing import Any

import structlog

from ...common.exceptions import NotFoundError
from ...config import settings
from ...database import AsyncSessionLocal
from ...models.rag import RagIngestionRun
from . import metrics, profiles, prompt
from .clients import chroma, infinity, ollama
from .limiter import LimiterTimeout, Priority, heavy_work
from .tokenization import UnknownModel, truncate_query

logger = structlog.get_logger()

__all__ = [
    "PipelineConfig",
    "Mode",
    "Candidate",
    "Metrics",
    "PipelineResult",
    "PipelineError",
    "ModelUnavailable",
    "PromptTooLong",
    "ProfileNotFound",
    "ProfileNotReady",
    "EmbeddingModelUnavailable",
    "EmbedError",
    "CollectionGone",
    "RetrievalError",
    "GenerationError",
    "GenerationBusy",
    "answer",
]


# --- errors ----------------------------------------------------------------


class PipelineError(Exception):
    code = "internal"


class ModelUnavailable(PipelineError):
    """The generation model isn't pulled; there is no fallback (§7.2)."""

    code = "model_unavailable"


class ProfileNotFound(PipelineError):
    code = "profile_not_found"


class ProfileNotReady(PipelineError):
    """The profile has no successful ingestion run."""

    code = "profile_not_ready"


class EmbedError(PipelineError):
    """Infinity unreachable, timed out, or returned an error."""

    code = "embed_error"


class EmbeddingModelUnavailable(EmbedError):
    """Infinity doesn't serve the profile's embedding model (§7 step 1)."""


class CollectionGone(PipelineError):
    """The profile's active collection is missing (§8.6)."""

    code = "collection_gone"


class RetrievalError(PipelineError):
    code = "chroma_error"


class GenerationError(PipelineError):
    """Ollama unreachable, error response, or past its total timeout."""

    code = "ollama_error"


class GenerationBusy(PipelineError):
    """The heavy-work limiter wait exceeded its bound (§6.8)."""

    code = "busy"


class PromptTooLong(PipelineError):
    """The prompt can't fit `num_ctx` (§7.4); `reason` is `fixed_parts` or
    `no_source_fits`."""

    code = "prompt_too_long"

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# --- inputs and outputs ------------------------------------------------------


@dataclass(frozen=True)
class PipelineConfig:
    """The per-question configuration (§7, §12): compare takes all four from
    the request; live answers use the active profile and the env defaults."""

    ingestion_profile: str
    similarity_threshold: float
    system_prompt: str
    generation_model: str


class Mode(enum.Enum):
    """Which limiter priority and Ollama bounds apply (§6.8, §7.2)."""

    COMPARE = "compare"
    LIVE = "live"

    @property
    def priority(self) -> Priority:
        return Priority.COMPARE if self is Mode.COMPARE else Priority.LIVE

    @property
    def limiter_wait_s(self) -> float:
        if self is Mode.COMPARE:
            return settings.COMPARE_LIMITER_WAIT_S
        return settings.LIVE_LIMITER_WAIT_S

    @property
    def ollama_timeout_s(self) -> float:
        if self is Mode.COMPARE:
            return settings.OLLAMA_TIMEOUT_S
        return settings.LIVE_OLLAMA_TIMEOUT_S


@dataclass(frozen=True)
class Candidate:
    id: str
    resource_type: str
    source_url: str
    similarity_score: float  # 1 - cosine distance, raw: may be negative, never clamped
    text: str  # the stored document: no document_prefix; the full pair for Q&A
    metadata: dict[str, Any]  # §9.1, for build_citation and de-duplication


@dataclass(frozen=True)
class Metrics:
    embedding_time_ms: int
    retrieval_time_ms: int
    generation_time_ms: int
    cpu_percent: float


@dataclass(frozen=True)
class PipelineResult:
    matched: bool
    candidates: list[Candidate]  # top RAG_TOP_K, below-threshold ones included
    context: list[Candidate]  # the prompt sources and, in order, the citations
    answer: str | None  # None when unmatched; "" when generation was empty
    metrics: Metrics
    profile_id: int
    profile_name: str
    embedding_model: str
    run_id: int
    collection_name: str
    # Diagnostics for logs and the live attempt row, never the compare response.
    top_similarity: float | None = None
    query_truncated: bool = False
    generation_truncated: bool = False
    empty_output: bool = False
    limiter_wait_ms: int = 0
    prompt_tokens: int | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _Profile:
    id: int
    name: str
    embedding_model: str
    query_instruction: str
    active_run_id: int


# --- MySQL reads (each in its own short session) -----------------------------


async def _load_profile(course_id: int, name: str) -> _Profile:
    async with AsyncSessionLocal() as db:
        try:
            row = await profiles.get_profile(db, course_id, name)
        except NotFoundError:
            raise ProfileNotFound(name) from None
        if row.active_run_id is None:
            raise ProfileNotReady(name)
        return _Profile(
            id=row.id,
            name=row.name,
            embedding_model=row.embedding_model,
            query_instruction=row.query_instruction,
            active_run_id=row.active_run_id,
        )


async def _load_collection(run_id: int) -> str:
    async with AsyncSessionLocal() as db:
        run = await db.get(RagIngestionRun, run_id)
        if run is None or not run.collection_name:
            raise CollectionGone(f"run {run_id}")
        return run.collection_name


# --- pure helpers --------------------------------------------------------------


def _collapse(hits: list[chroma.QueryHit], top_k: int) -> list[Candidate]:
    """Nearest first; one entry per Q&A pair (best key window), then top_k."""
    seen: set[str] = set()
    out: list[Candidate] = []
    for hit in sorted(hits, key=lambda h: h.distance):
        key = str(hit.metadata.get("pair_id") or f"id:{hit.id}")
        if key in seen:
            continue
        seen.add(key)
        out.append(
            Candidate(
                id=hit.id,
                resource_type=str(hit.metadata.get("resource_type", "")),
                source_url=str(hit.metadata.get("source_url", "")),
                similarity_score=1.0 - hit.distance,
                text=hit.document,
                metadata=hit.metadata,
            )
        )
        if len(out) == top_k:
            break
    return out


def _citation_key(meta: dict[str, Any]) -> tuple:
    if meta.get("resource_type") == "historical_qa":
        return ("qa", meta.get("question_id"))
    return (
        "file",
        meta.get("snapshot_id"),
        meta.get("source_url"),
        meta.get("file_path"),
        meta.get("line_start"),
        meta.get("line_end"),
        meta.get("page"),
        meta.get("vis_start"),
        meta.get("vis_end"),
    )


def _dedupe(candidates: list[Candidate]) -> list[Candidate]:
    """By citation target, then by content hash; the higher rank wins (§7 step 5)."""
    targets: set[tuple] = set()
    hashes: set[str] = set()
    out: list[Candidate] = []
    for c in candidates:
        key = _citation_key(c.metadata)
        if key in targets:
            continue
        targets.add(key)
        digest = c.metadata.get("content_sha256")
        if digest and digest in hashes:
            continue
        if digest:
            hashes.add(digest)
        out.append(c)
    return out


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))


# --- the pipeline --------------------------------------------------------------


async def answer(
    course_id: int, question: str, cfg: PipelineConfig, mode: Mode
) -> PipelineResult:
    # Step 0: the generation model, then the fixed prompt parts. Both depend
    # only on the request, so they fail the same way matched or not.
    try:
        pulled = await ollama.is_model_pulled(
            cfg.generation_model, timeout=settings.OLLAMA_TAGS_TIMEOUT_S
        )
    except ollama.OllamaError as exc:
        raise GenerationError(type(exc).__name__) from exc
    if not pulled:
        raise ModelUnavailable(cfg.generation_model)
    try:
        prompt.check_fixed_parts(cfg.system_prompt, question)
    except prompt.PromptTooLong as exc:
        raise PromptTooLong(exc.reason) from exc

    # Step 1: the course's profile, which must be ready and served.
    profile = await _load_profile(course_id, cfg.ingestion_profile)
    try:
        served = await infinity.list_models(timeout=settings.INFINITY_MODELS_TIMEOUT_S)
    except infinity.InfinityError as exc:
        raise EmbedError(type(exc).__name__) from exc
    if profile.embedding_model not in served:
        raise EmbeddingModelUnavailable(profile.embedding_model)

    # Step 2: embed with the profile's own model; truncation is explicit.
    try:
        query_text, query_truncated = truncate_query(
            profile.embedding_model, profile.query_instruction + question
        )
    except UnknownModel as exc:
        raise EmbeddingModelUnavailable(profile.embedding_model) from exc
    cpu_before = metrics.cpu_snapshot()
    started = time.monotonic()
    try:
        [vector] = await infinity.embed(
            profile.embedding_model, [query_text], timeout=settings.INFINITY_TIMEOUT_S
        )
    except infinity.InfinityError as exc:
        raise EmbedError(type(exc).__name__) from exc
    embedding_ms = _ms(time.monotonic() - started)

    # Step 3: one query against the active collection, resolved just before.
    collection = await _load_collection(profile.active_run_id)
    started = time.monotonic()
    try:
        hits = await chroma.query(
            collection,
            vector,
            n_results=settings.RAG_TOP_K * 2,
            timeout=settings.CHROMA_TIMEOUT_S,
        )
    except chroma.CollectionNotFound as exc:
        raise CollectionGone(collection) from exc
    except chroma.ChromaError as exc:
        raise RetrievalError(type(exc).__name__) from exc
    candidates = _collapse(hits, settings.RAG_TOP_K)
    retrieval_ms = _ms(time.monotonic() - started)

    common = dict(
        candidates=candidates,
        profile_id=profile.id,
        profile_name=profile.name,
        embedding_model=profile.embedding_model,
        run_id=profile.active_run_id,
        collection_name=collection,
        top_similarity=candidates[0].similarity_score if candidates else None,
        query_truncated=query_truncated,
    )

    # Step 4: the gate. Unmatched questions never reach the limiter or Ollama.
    matched = bool(candidates) and (
        candidates[0].similarity_score >= cfg.similarity_threshold
    )
    if not matched:
        result = PipelineResult(
            matched=False,
            context=[],
            answer=None,
            metrics=Metrics(
                embedding_time_ms=embedding_ms,
                retrieval_time_ms=retrieval_ms,
                generation_time_ms=0,
                cpu_percent=metrics.cpu_percent_between(
                    cpu_before, metrics.cpu_snapshot()
                ),
            ),
            **common,
        )
        _log(course_id, result, mode)
        return result

    # Step 5: qualifying, de-duplicated sources that fit the budget, whole.
    qualifying = _dedupe(
        [c for c in candidates if c.similarity_score >= cfg.similarity_threshold]
    )
    try:
        built = prompt.build_prompt(
            cfg.system_prompt, question, [(c.metadata, c.text) for c in qualifying]
        )
    except prompt.PromptTooLong as exc:
        raise PromptTooLong(exc.reason) from exc
    context = [qualifying[i] for i in built.selected]

    # Step 6: generate under the limiter. On timeout the client closes the
    # connection before the slot is released (§6.8).
    generation_ms = 0
    try:
        async with heavy_work.hold(
            mode.priority, timeout=mode.limiter_wait_s
        ) as waited:
            started = time.monotonic()
            try:
                reply = await ollama.chat(
                    cfg.generation_model,
                    built.system,
                    built.user,
                    timeout=mode.ollama_timeout_s,
                )
            finally:
                generation_ms = _ms(time.monotonic() - started)
    except LimiterTimeout as exc:
        raise GenerationBusy(str(exc)) from exc
    except ollama.ModelNotPulled as exc:
        raise ModelUnavailable(cfg.generation_model) from exc
    except ollama.OllamaError as exc:
        raise GenerationError(type(exc).__name__) from exc

    # Step 7.
    empty = not reply.content.strip()
    result = PipelineResult(
        matched=True,
        context=context,
        answer="" if empty else reply.content,
        metrics=Metrics(
            embedding_time_ms=embedding_ms,
            retrieval_time_ms=retrieval_ms,
            generation_time_ms=generation_ms,
            cpu_percent=metrics.cpu_percent_between(cpu_before, metrics.cpu_snapshot()),
        ),
        generation_truncated=reply.truncated,
        empty_output=empty,
        limiter_wait_ms=_ms(waited),
        prompt_tokens=built.prompt_tokens,
        diagnostics={
            "ollama_prompt_eval_count": reply.prompt_eval_count,
            "ollama_eval_count": reply.eval_count,
            "ollama_load_ms": reply.load_duration_ms,
            "context_tokens": built.context_tokens,
        },
        **common,
    )
    _log(course_id, result, mode)
    return result


def _log(course_id: int, result: PipelineResult, mode: Mode) -> None:
    # Identifiers and numbers only: never the question, prompt or answer text.
    logger.info(
        "rag_pipeline",
        mode=mode.value,
        course_id=course_id,
        profile=result.profile_name,
        run_id=result.run_id,
        matched=result.matched,
        top_similarity=result.top_similarity,
        candidates=len(result.candidates),
        sources=len(result.context),
        query_truncated=result.query_truncated,
        generation_truncated=result.generation_truncated,
        empty_output=result.empty_output,
        limiter_wait_ms=result.limiter_wait_ms,
        prompt_tokens=result.prompt_tokens,
        **result.diagnostics,
        **{f"m_{k}": v for k, v in result.metrics.__dict__.items()},
    )
