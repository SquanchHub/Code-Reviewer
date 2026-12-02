"""
Live AI answers: the attempt runner, sweeper and recovery
(docs/design-rag.md §6.4–§6.7).

    run_attempt(question_id, reservation)          # a BackgroundTask, after the 201
      1. claim:    pending → running, with a fresh claim token and a lease
      2. read:     question + live config (short session); a CLOSED thread skips work
      3. work:     rag_pipeline.answer(...) with no transaction open, under
                   AI_ATTEMPT_TIMEOUT_S; citation rows are built here
      4. finalize: one short transaction, question then attempt FOR UPDATE; only
                   the claim-token holder of a still-running attempt writes, and
                   a thread that is CLOSED now discards the answer
      finally: the reservation is released (idempotent)

Every phase uses its own AsyncSessionLocal() session, never the request's, and
every AI session sets `innodb_lock_wait_timeout = AI_LOCK_WAIT_S` (§6.6). No
AI failure can reach the request that saved the question: the question and
its attempt row were committed before this runs.

Finalize is the only place an outcome is written. It decides only on rows read
with FOR UPDATE and populate_existing, never on `_get_question`'s plain read
(§6.6 trap). On a deadlock (1213) or lock-wait timeout (1205) it retries once;
if that fails it records `failed('db_error')`; if even that fails the lease
expires and the sweeper fails the attempt.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from ...config import settings
from ...database import AsyncSessionLocal
from ...models.qa import Post, Question
from ...models.rag import (
    ATTEMPT_ERROR_CODES,
    AiAnswerAttempt,
    AiAnswerCitation,
    RagIngestionProfile,
    RagResource,
)
from . import pipeline, profiles
from .backlog import Reservation, ai_backlog
from .citations import build_citation

logger = structlog.get_logger()

EXCERPT_CHARS = 300
_LOCK_ERRORS = {1213, 1205}  # deadlock, lock wait timeout


# --- the request side (§6.4) ---------------------------------------------------


async def initial_status(
    db: AsyncSession, course_id: int, reservation: Reservation | None
) -> str:
    """The attempt's status at question creation: no active profile wins, then busy."""
    if await profiles.active_profile_id(db, course_id) is None:
        return "skipped_no_profile"
    if reservation is None:
        return "skipped_busy"
    return "pending"


def hand_off(reservation: Reservation, question_id: int) -> None:
    """Ownership of the reservation passes to `run_attempt` here (§6.4)."""
    ai_backlog.bind(reservation, question_id)


# --- outcomes ------------------------------------------------------------------


@dataclass
class Outcome:
    status: str  # answered | no_match | failed | skipped_closed | skipped_no_profile
    error_code: str | None = None
    answer: str | None = None
    citations: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)  # attempt columns to record


def _failed(code: str, meta: dict[str, Any] | None = None) -> Outcome:
    if code not in ATTEMPT_ERROR_CODES:
        code = "internal"
    return Outcome("failed", error_code=code, meta=meta or {})


# --- sessions ------------------------------------------------------------------


async def _ai_session_setup(db: AsyncSession) -> None:
    await db.execute(
        text("SET SESSION innodb_lock_wait_timeout = :s"),
        {"s": int(settings.AI_LOCK_WAIT_S)},
    )


def _mysql_code(exc: BaseException) -> int | None:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


# --- 1. claim ------------------------------------------------------------------


async def claim(question_id: int) -> str | None:
    """pending → running, atomically. Returns the claim token, or None if the
    attempt isn't pending (someone else owns it, or it's terminal)."""
    token = str(uuid.uuid4())
    async with AsyncSessionLocal() as db:
        await _ai_session_setup(db)
        result = await db.execute(
            text(
                "UPDATE ai_answer_attempts SET status = 'running', claim_token = :tok, "
                "started_at = NOW(), lease_expires_at = NOW() + INTERVAL :lease SECOND "
                "WHERE question_id = :q AND status = 'pending'"
            ),
            {"tok": token, "lease": int(settings.AI_ATTEMPT_LEASE_S), "q": question_id},
        )
        await db.commit()
    return token if result.rowcount == 1 else None


# --- 2. + 3. read and work -----------------------------------------------------


@dataclass(frozen=True)
class _Work:
    course_id: int
    status: str
    question_text: str
    profile_name: str | None
    threshold: float | None


async def _read(question_id: int) -> _Work | None:
    """Short plain read (an optimisation: finalize re-checks with a lock)."""
    async with AsyncSessionLocal() as db:
        question = await db.get(Question, question_id)
        if question is None:
            return None
        profile_name = threshold = None
        active_id = await profiles.active_profile_id(db, question.course_id)
        if active_id is not None:
            profile = await db.get(RagIngestionProfile, active_id)
            if profile is not None:
                profile_name, threshold = profile.name, profile.default_threshold
        return _Work(
            course_id=question.course_id,
            status=question.status,
            question_text=f"{question.title}\n\n{question.body}",
            profile_name=profile_name,
            threshold=threshold,
        )


async def _display_names(resource_ids: set[int]) -> dict[int, str]:
    if not resource_ids:
        return {}
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(RagResource.id, RagResource.display_name).where(
                RagResource.id.in_(resource_ids)
            )
        )
        return {rid: name for rid, name in rows}


def citation_row(
    rank: int, candidate: pipeline.Candidate, display_name: str | None
) -> dict[str, Any]:
    """An ai_answer_citations row for one context source (§9.3, §6.1 label)."""
    meta = candidate.metadata
    target = build_citation(meta)
    row: dict[str, Any] = {
        "rank": rank,
        "resource_type": meta["resource_type"],
        "target_kind": target["target_kind"],
        "source_url": target["source_url"],
        "open_url": target.get("open_url"),
        "excerpt": candidate.text[:EXCERPT_CHARS],
    }
    if meta["resource_type"] == "historical_qa":
        row["label"] = f"Earlier thread: {meta.get('section_path', '')}"
        row["question_id"] = meta.get("question_id")
    else:
        location = target["location"]
        parts = [
            display_name or "Course material",
            meta.get("file_path"),
            location.get("label"),
        ]
        row["label"] = " · ".join(p for p in parts if p)
        row.update(
            resource_id=meta.get("resource_id"),
            snapshot_id=meta.get("snapshot_id"),
            file_path=meta.get("file_path"),
            line_start=meta.get("line_start"),
            line_end=meta.get("line_end"),
            page=meta.get("page"),
            frag_start=meta.get("frag_start"),
            frag_end=meta.get("frag_end"),
        )
    row["label"] = row["label"][:512]
    return row


async def _work(question_id: int) -> Outcome:
    work = await _read(question_id)
    if work is None:
        return _failed("internal")
    if work.status == "CLOSED":
        return Outcome("skipped_closed")
    if work.profile_name is None:
        return Outcome("skipped_no_profile")

    cfg = pipeline.PipelineConfig(
        ingestion_profile=work.profile_name,
        similarity_threshold=work.threshold,
        system_prompt=settings.RAG_DEFAULT_SYSTEM_PROMPT,
        generation_model=settings.RAG_DEFAULT_GENERATION_MODEL,
    )
    meta: dict[str, Any] = {
        "ingestion_profile": cfg.ingestion_profile,
        "generation_model": cfg.generation_model,
        "threshold_used": cfg.similarity_threshold,
        "system_prompt": cfg.system_prompt,
    }
    try:
        result = await pipeline.answer(
            work.course_id, work.question_text, cfg, pipeline.Mode.LIVE
        )
    except pipeline.PipelineError as exc:
        return _failed(exc.code, meta)

    meta.update(
        ingestion_run_id=result.run_id,
        embedding_model=result.embedding_model,
        top_similarity=result.top_similarity,
        query_truncated=result.query_truncated,
        truncated=result.generation_truncated,
    )
    if not result.matched:
        return Outcome("no_match", meta=meta)
    if result.empty_output:
        return _failed("empty_output", meta)
    names = await _display_names(
        {
            c.metadata["resource_id"]
            for c in result.context
            if "resource_id" in c.metadata
        }
    )
    citations = [
        citation_row(rank, c, names.get(c.metadata.get("resource_id")))
        for rank, c in enumerate(result.context, start=1)
    ]
    return Outcome("answered", answer=result.answer, citations=citations, meta=meta)


# --- 4. finalize ---------------------------------------------------------------


async def _finalize_once(question_id: int, token: str, outcome: Outcome) -> str:
    async with AsyncSessionLocal() as db:
        await _ai_session_setup(db)
        question = (
            await db.execute(
                select(Question)
                .where(Question.id == question_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        attempt = (
            await db.execute(
                select(AiAnswerAttempt)
                .where(AiAnswerAttempt.question_id == question_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if (
            question is None
            or attempt is None
            or attempt.status != "running"
            or attempt.claim_token != token
        ):
            await db.commit()
            return "discarded"

        status = outcome.status
        if status == "answered" and question.status == "CLOSED":
            status = "skipped_closed"
        if status == "answered":
            post = Post(
                question_id=question_id,
                author_user_id=None,
                author_role="AI",
                kind="ANSWER",
                body=outcome.answer,
            )
            db.add(post)
            await db.flush()
            for row in outcome.citations:
                db.add(AiAnswerCitation(post_id=post.id, **row))
            attempt.post_id = post.id

        for key, value in outcome.meta.items():
            setattr(attempt, key, value)
        attempt.status = status
        attempt.error_code = outcome.error_code if status == "failed" else None
        attempt.lease_expires_at = None
        await db.flush()
        await db.execute(
            text("UPDATE ai_answer_attempts SET finished_at = NOW() WHERE id = :id"),
            {"id": attempt.id},
        )
        await db.commit()
        return status


async def _fail_if_owned(question_id: int, token: str, code: str) -> bool:
    """Best effort, token-checked: running → failed(code) in a new short txn."""
    async with AsyncSessionLocal() as db:
        await _ai_session_setup(db)
        result = await db.execute(
            text(
                "UPDATE ai_answer_attempts SET status = 'failed', error_code = :code, "
                "finished_at = NOW(), lease_expires_at = NULL "
                "WHERE question_id = :q AND status = 'running' AND claim_token = :tok"
            ),
            {"code": code, "q": question_id, "tok": token},
        )
        await db.commit()
    return result.rowcount == 1


async def finalize(question_id: int, token: str, outcome: Outcome) -> str:
    for try_number in (1, 2):
        try:
            return await _finalize_once(question_id, token, outcome)
        except DBAPIError as exc:
            if _mysql_code(exc) not in _LOCK_ERRORS:
                raise
            logger.warning(
                "ai_finalize_lock_error",
                question_id=question_id,
                mysql_code=_mysql_code(exc),
                try_number=try_number,
            )
    try:
        await _fail_if_owned(question_id, token, "db_error")
        return "failed"
    except Exception:
        logger.exception("ai_finalize_db_error_unrecorded", question_id=question_id)
        return "unrecorded"  # the lease expires and the sweeper fails it (§6.6)


# --- the runner ----------------------------------------------------------------


async def run_attempt(question_id: int, reservation: Reservation) -> None:
    token: str | None = None
    try:
        token = await claim(question_id)
        if token is None:
            logger.info("ai_attempt_not_claimed", question_id=question_id)
            return
        try:
            async with asyncio.timeout(settings.AI_ATTEMPT_TIMEOUT_S):
                outcome = await _work(question_id)
        except TimeoutError:
            outcome = _failed("timeout")
        status = await finalize(question_id, token, outcome)
        logger.info(
            "ai_attempt_finished",
            question_id=question_id,
            status=status,
            error_code=outcome.error_code,
        )
    except Exception:
        logger.exception("ai_attempt_internal_error", question_id=question_id)
        if token is not None:
            try:
                await _fail_if_owned(question_id, token, "internal")
            except Exception:
                logger.exception(
                    "ai_attempt_internal_unrecorded", question_id=question_id
                )
    finally:
        reservation.release()


# --- recovery (§6.7) -------------------------------------------------------------


async def recover_at_startup() -> int:
    """Every pending/running attempt belonged to a previous process → abandoned.

    Correct only because production runs a single backend process (§6.7).
    """
    async with AsyncSessionLocal() as db:
        await _ai_session_setup(db)
        result = await db.execute(
            text(
                "UPDATE ai_answer_attempts SET status = 'failed', error_code = 'abandoned', "
                "finished_at = NOW(), lease_expires_at = NULL "
                "WHERE status IN ('pending', 'running')"
            )
        )
        await db.commit()
    if result.rowcount:
        logger.warning("ai_attempts_abandoned", count=result.rowcount)
    return result.rowcount


_SWEEPS = (
    (
        "lease_expired",
        "status = 'running' AND lease_expires_at < NOW()",
    ),
    (
        "stale_pending",
        "status = 'pending' AND created_at < NOW() - INTERVAL :max_age SECOND",
    ),
)


async def sweep_once() -> dict[str, int]:
    """Fail overrun attempts and release their reservations. Repeating is harmless."""
    swept = {"lease_expired": 0, "stale_pending": 0}
    params = {"max_age": int(settings.AI_PENDING_MAX_AGE_S)}
    async with AsyncSessionLocal() as db:
        await _ai_session_setup(db)
        for code, condition in _SWEEPS:
            ids = (
                (
                    await db.execute(
                        text(
                            f"SELECT question_id FROM ai_answer_attempts WHERE {condition}"
                        ),
                        params,
                    )
                )
                .scalars()
                .all()
            )
            for question_id in ids:
                result = await db.execute(
                    text(
                        "UPDATE ai_answer_attempts SET status = 'failed', error_code = :code, "
                        "finished_at = NOW(), lease_expires_at = NULL "
                        f"WHERE question_id = :q AND {condition}"
                    ),
                    {**params, "code": code, "q": question_id},
                )
                await db.commit()
                if result.rowcount == 1:
                    swept[code] += 1
                    ai_backlog.release_for(question_id)
    if any(swept.values()):
        logger.warning("ai_attempts_swept", **swept)
    return swept


async def sweeper_loop(
    interval_s: float | None = None,
    sweep: Callable[[], Awaitable[dict[str, int]]] = sweep_once,
) -> None:
    """Runs until cancelled (lifespan shutdown). A failed sweep is logged and retried."""
    while True:
        await asyncio.sleep(
            settings.AI_SWEEP_INTERVAL_S if interval_s is None else interval_s
        )
        try:
            await sweep()
        except Exception:
            logger.exception("ai_sweep_failed")
