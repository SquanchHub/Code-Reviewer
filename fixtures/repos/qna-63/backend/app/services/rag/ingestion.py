"""
Ingestion runs, staged collections and garbage collection
(docs/design-rag.md §8.6, §6.8).

A run builds one profile's index from every non-archived resource's current
snapshot plus historical Q&A, into its own staging collection
`qna_p{profile}_r{run}`:

    split → fallback window → fit check → embed in batches (each batch holds
    the heavy-work limiter at ingestion priority) → add to the collection

On success one transaction makes the run the profile's active run and retires
the previous one. On failure the staging collection is dropped and the active
run is untouched, so readers never see a partial or mixed collection.

Runs execute in an in-process queue: at most one running plus
INGEST_QUEUE_MAX queued, and at most one in flight per profile. Like the rest
of the RAG work, this assumes a single backend process (§6.7, §19.2).

Garbage collection runs at startup and at the start of every run, dropping:
(a) collections of runs retired more than RAG_RETENTION_S ago, (b) leftover
collections of failed runs, and at startup only (c) runs left pending or
running (→ failed('abandoned')) and `qna_*` collections no run references.
"""

from __future__ import annotations

import asyncio
import itertools
from collections import Counter, deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...common.exceptions import QnaError
from ...config import settings
from ...database import AsyncSessionLocal
from ...models.rag import (
    RagFile,
    RagIngestionProfile,
    RagIngestionRun,
    RagResource,
    RagSnapshot,
)
from .chunking import (
    UnreadablePdf,
    chunk_markdown,
    chunk_pdf,
    chunk_web,
    decode_text,
    extract_visible_text,
    split_pdf,
    text_fragment,
)
from .citations import (
    WEB_TYPES,
    file_chunk_metadata,
    qa_chunk_metadata,
    resource_type_for,
)
from .clients import chroma, infinity
from .historical_qa import build_pairs, load_threads, qa_source_ref
from .limiter import LimiterTimeout, Priority, heavy_work
from .tokenization import ChunkTooLong, check_fit, content_limit

logger = structlog.get_logger()

EMBED_BATCH = 32
# Key windows for historical Q&A use the baseline's overlap (§8.4).
QA_KEY_OVERLAP = 32
CHROMA_TIMEOUT_S = 30.0


def _utcnow() -> datetime:
    """Naive UTC, as the DATETIME columns store it."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def collection_name(profile_id: int, run_id: int) -> str:
    return f"qna_p{profile_id}_r{run_id}"


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------


class IngestRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(eq=False)
class _Reservation:
    profile_id: int
    done: bool = False


@dataclass
class IngestionQueue:
    """One run at a time; `reserve` is synchronous, so a capacity or
    same-profile check can't race with another request between the check
    and the run row's commit."""

    execute: Callable[[int], Awaitable[None]]
    max_queued: Callable[[], int]
    _reserved: set[_Reservation] = field(default_factory=set)
    _pending: deque[tuple[int, int]] = field(
        default_factory=deque
    )  # (run_id, profile_id)
    _running: tuple[int, int] | None = None
    _task: asyncio.Task | None = None

    def _profiles_in_flight(self) -> set[int]:
        ids = {r.profile_id for r in self._reserved} | {p for _, p in self._pending}
        if self._running:
            ids.add(self._running[1])
        return ids

    def reserve(self, profile_id: int) -> _Reservation:
        if profile_id in self._profiles_in_flight():
            raise IngestRefused("run_active")
        waiting = len(self._reserved) + len(self._pending)
        # The first run in an idle queue starts at once, so it doesn't queue.
        if waiting >= self.max_queued() + (0 if self._running else 1):
            raise IngestRefused("queue_full")
        token = _Reservation(profile_id)
        self._reserved.add(token)
        return token

    def cancel(self, token: _Reservation) -> None:
        self._reserved.discard(token)
        token.done = True

    def enqueue(self, token: _Reservation, run_id: int) -> None:
        if token.done or token not in self._reserved:
            raise RuntimeError("reservation already used or cancelled")
        self.cancel(token)
        self._pending.append((run_id, token.profile_id))
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._worker())

    async def _worker(self) -> None:
        while self._pending:
            self._running = self._pending.popleft()
            try:
                await self.execute(self._running[0])
            except Exception:
                logger.exception("rag_run_worker_error", run_id=self._running[0])
            finally:
                self._running = None

    async def drain(self) -> None:
        while self._task is not None and not self._task.done():
            await asyncio.shield(self._task)

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


# ---------------------------------------------------------------------------
# Starting a run (request side)
# ---------------------------------------------------------------------------


async def _retired_in_window(db: AsyncSession, profile_id: int) -> int:
    cutoff = _utcnow() - timedelta(seconds=settings.RAG_RETENTION_S)
    return await db.scalar(
        select(func.count())
        .select_from(RagIngestionRun)
        .where(
            RagIngestionRun.profile_id == profile_id,
            RagIngestionRun.retired_at.is_not(None),
            RagIngestionRun.retired_at > cutoff,
            RagIngestionRun.collection_name.is_not(None),
        )
    )


_REFUSALS = {
    "run_active": ("RUN_ACTIVE", "This profile already has a run pending or running"),
    "queue_full": ("QUEUE_FULL", "The ingestion queue is full; try again later"),
    "retired_cap": (
        "RETIRED_CAP",
        "This profile has too many retired versions still in retention; try again later",
    ),
}


def refusal_error(code: str) -> QnaError:
    error, message = _REFUSALS[code]
    return QnaError(error, message, 409)


async def start_run(db: AsyncSession, profile: RagIngestionProfile) -> RagIngestionRun:
    """Create a pending run and queue it. Commits. Raises QnaError(409) for
    a profile with a run in flight, a full queue, or the retired cap."""
    try:
        token = queue.reserve(profile.id)
    except IngestRefused as exc:
        raise refusal_error(exc.code) from None
    try:
        in_db = await db.scalar(
            select(func.count())
            .select_from(RagIngestionRun)
            .where(
                RagIngestionRun.profile_id == profile.id,
                RagIngestionRun.status.in_(("pending", "running")),
            )
        )
        if in_db:
            raise refusal_error("run_active")
        if (
            await _retired_in_window(db, profile.id)
            >= settings.RAG_MAX_RETIRED_PER_PROFILE
        ):
            raise refusal_error("retired_cap")
        run = RagIngestionRun(profile_id=profile.id, status="pending")
        db.add(run)
        await db.flush()
        run.collection_name = collection_name(profile.id, run.id)
        await db.commit()
        await db.refresh(run)
    except BaseException:
        queue.cancel(token)
        raise
    queue.enqueue(token, run.id)
    logger.info("rag_run_queued", run_id=run.id, profile_id=profile.id)
    return run


# ---------------------------------------------------------------------------
# Executing a run (worker side)
# ---------------------------------------------------------------------------


class RunFailed(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class _Entry:
    id: str
    embed_input: str  # document_prefix + the chunk (or key window)
    document: str  # what Chroma stores and compare returns (§10.1)
    metadata: dict[str, Any]


@dataclass
class _Batcher:
    """Embeds and adds entries in batches as they are produced, so a run
    never holds every vector in memory."""

    model: str
    collection: str
    pending: list[_Entry] = field(default_factory=list)
    added: int = 0

    async def add(self, entry: _Entry) -> None:
        self.pending.append(entry)
        if len(self.pending) >= EMBED_BATCH:
            await self.flush()

    async def flush(self) -> None:
        if not self.pending:
            return
        batch, self.pending = self.pending, []
        async with heavy_work.hold(
            Priority.INGEST, timeout=settings.INGEST_LIMITER_WAIT_S
        ):
            vectors = await infinity.embed(
                self.model,
                [e.embed_input for e in batch],
                timeout=settings.INFINITY_INGEST_TIMEOUT_S,
            )
        await chroma.add(
            self.collection,
            ids=[e.id for e in batch],
            embeddings=vectors,
            documents=[e.document for e in batch],
            metadatas=[e.metadata for e in batch],
            timeout=CHROMA_TIMEOUT_S,
        )
        self.added += len(batch)


def content_type_charset(content_type: str) -> str | None:
    for param in content_type.split(";")[1:]:
        key, _, value = param.strip().partition("=")
        if key.lower() == "charset" and value:
            return value.strip('"')
    return None


async def _ingest_resources(
    db: AsyncSession,
    run: RagIngestionRun,
    profile: RagIngestionProfile,
    batcher: _Batcher,
    counts: Counter,
) -> dict[str, str]:
    result = await db.execute(
        select(RagResource, RagSnapshot)
        .join(RagSnapshot, RagSnapshot.id == RagResource.current_snapshot_id)
        .where(
            RagResource.course_id == profile.course_id,
            RagResource.archived_at.is_(None),
        )
        .order_by(RagResource.id)
    )
    source_refs: dict[str, str] = {}
    for resource, snapshot in result.all():
        source_refs[str(resource.id)] = snapshot.source_ref
        files = (
            await db.execute(
                select(RagFile)
                .where(RagFile.snapshot_id == snapshot.id)
                .order_by(RagFile.path)
            )
        ).scalars()
        for file_index, f in enumerate(files):
            rtype = resource_type_for(resource.type, f.path)
            spec = profile.chunking[rtype]
            visible = None
            if rtype in WEB_TYPES:
                visible = extract_visible_text(
                    f.content, content_type_charset(f.content_type)
                )
                chunks = chunk_web(visible, spec["size"], spec["overlap"])
            elif rtype == "repo_markdown":
                chunks = chunk_markdown(
                    decode_text(f.content), spec["size"], spec["overlap"]
                )
            else:
                try:
                    chunks = chunk_pdf(
                        split_pdf(f.content), spec["size"], spec["overlap"]
                    )
                except UnreadablePdf:
                    counts["skipped_unreadable_pdf"] += 1
                    continue
            for chunk_index, chunk in enumerate(chunks):
                fragment = None
                if visible is not None:
                    fragment = text_fragment(visible, chunk.start, chunk.end)
                    if fragment is None:
                        counts["fragment_fallbacks"] += 1
                check_fit(profile.embedding_model, profile.document_prefix, chunk.text)
                meta = file_chunk_metadata(
                    course_id=profile.course_id,
                    profile_id=profile.id,
                    run_id=run.id,
                    resource=resource,
                    snapshot_id=snapshot.id,
                    source_ref=snapshot.source_ref,
                    # A URL-origin page is cited by its URL, not a stored path.
                    file_path=None
                    if resource.origin == "url" and visible is not None
                    else f.path,
                    chunk=chunk,
                    chunk_index=chunk_index,
                    fragment=fragment,
                )
                await batcher.add(
                    _Entry(
                        f"r{resource.id}-s{snapshot.id}-f{file_index}-c{chunk_index}",
                        profile.document_prefix + chunk.text,
                        chunk.text,
                        meta,
                    )
                )
                counts[rtype] += 1
    return source_refs


async def _ingest_historical_qa(
    db: AsyncSession,
    run: RagIngestionRun,
    profile: RagIngestionProfile,
    batcher: _Batcher,
    counts: Counter,
) -> str:
    pairs, skipped = build_pairs(
        await load_threads(db, profile.course_id),
        window_size=content_limit(profile.embedding_model),
        window_overlap=QA_KEY_OVERLAP,
        max_pair_tokens=settings.RAG_PAIR_MAX_TOKENS,
    )
    counts.update(skipped)
    counts["historical_qa"] += len(pairs)
    source_ref = qa_source_ref(pairs)
    for pair in pairs:
        for w, window in enumerate(pair.key_windows):
            check_fit(profile.embedding_model, profile.document_prefix, window)
            meta = qa_chunk_metadata(
                course_id=profile.course_id,
                profile_id=profile.id,
                run_id=run.id,
                source_ref=source_ref,
                question_id=pair.question_id,
                title=pair.title,
                text=pair.text,
                key_window=w,
            )
            await batcher.add(
                _Entry(
                    f"qa-{pair.question_id}-w{w}",
                    profile.document_prefix + window,
                    pair.text,
                    meta,
                )
            )
            counts["historical_qa_windows"] += 1
    return source_ref


async def _fail(run_id: int, code: str) -> None:
    async with AsyncSessionLocal() as db:
        run = await db.get(RagIngestionRun, run_id)
        dropped = False
        if run.collection_name:
            try:
                await chroma.drop_collection(
                    run.collection_name, timeout=CHROMA_TIMEOUT_S
                )
                dropped = True
            except chroma.ChromaError:
                pass  # GC rule (b) retries
        run.status = "failed"
        run.error_code = code
        run.finished_at = _utcnow()
        if dropped:
            run.collection_name = None
        await db.commit()
    logger.warning("rag_run_failed", run_id=run_id, code=code)


async def execute_run(run_id: int) -> None:
    try:
        await collect_garbage(startup=False)
    except Exception:
        logger.exception("rag_gc_error")
    async with AsyncSessionLocal() as db:
        run = await db.get(RagIngestionRun, run_id)
        if run is None or run.status != "pending":
            return
        profile = await db.get(RagIngestionProfile, run.profile_id)
        run.status, run.started_at = "running", _utcnow()
        await db.commit()
        logger.info("rag_run_started", run_id=run_id, profile_id=profile.id)
        counts: Counter = Counter()
        try:
            try:
                served = await infinity.list_models(timeout=30)
            except infinity.InfinityError:
                raise RunFailed("embed_error") from None
            if profile.embedding_model not in served:
                raise RunFailed("embed_error")
            await chroma.create_collection(
                run.collection_name, timeout=CHROMA_TIMEOUT_S
            )
            batcher = _Batcher(profile.embedding_model, run.collection_name)
            source_refs = await _ingest_resources(db, run, profile, batcher, counts)
            qa_ref = await _ingest_historical_qa(db, run, profile, batcher, counts)
            await batcher.flush()
            source_refs["historical_qa"] = qa_ref
            counts["entries"] = batcher.added
        except RunFailed as exc:
            await db.rollback()
            await _fail(run_id, exc.code)
            return
        except ChunkTooLong:
            await db.rollback()
            await _fail(run_id, "chunk_too_long")
            return
        except LimiterTimeout:
            await db.rollback()
            await _fail(run_id, "busy")
            return
        except infinity.InfinityError:
            await db.rollback()
            await _fail(run_id, "embed_error")
            return
        except chroma.ChromaError:
            await db.rollback()
            await _fail(run_id, "chroma_error")
            return
        except Exception:
            logger.exception("rag_run_error", run_id=run_id)
            await db.rollback()
            await _fail(run_id, "internal")
            return

    # Switch versions in one transaction (§8.6).
    async with AsyncSessionLocal() as db:
        profile = (
            await db.execute(
                select(RagIngestionProfile)
                .where(RagIngestionProfile.id == profile.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        run = await db.get(RagIngestionRun, run_id)
        previous = profile.active_run_id
        now = _utcnow()
        profile.active_run_id = run.id
        if previous is not None:
            old = await db.get(RagIngestionRun, previous)
            if old is not None:
                old.retired_at = now
        run.status, run.finished_at = "succeeded", now
        run.counts, run.source_refs = dict(counts), source_refs
        await db.commit()
    logger.info("rag_run_succeeded", run_id=run_id, entries=counts["entries"])


queue = IngestionQueue(execute_run, max_queued=lambda: settings.INGEST_QUEUE_MAX)


# ---------------------------------------------------------------------------
# Garbage collection
# ---------------------------------------------------------------------------


async def collect_garbage(*, startup: bool) -> None:
    async with AsyncSessionLocal() as db:
        if startup:
            # The in-memory queue that held these runs is gone (§8.6 rule c).
            stale = (
                await db.execute(
                    select(RagIngestionRun).where(
                        RagIngestionRun.status.in_(("pending", "running"))
                    )
                )
            ).scalars()
            for run in stale:
                run.status, run.error_code, run.finished_at = (
                    "failed",
                    "abandoned",
                    _utcnow(),
                )
            await db.flush()
        cutoff = _utcnow() - timedelta(seconds=settings.RAG_RETENTION_S)
        doomed = (
            await db.execute(
                select(RagIngestionRun).where(
                    RagIngestionRun.collection_name.is_not(None),
                    or_(
                        RagIngestionRun.status == "failed",
                        RagIngestionRun.retired_at < cutoff,
                    ),
                )
            )
        ).scalars()
        for run in doomed:
            try:
                await chroma.drop_collection(
                    run.collection_name, timeout=CHROMA_TIMEOUT_S
                )
            except chroma.ChromaError:
                continue
            logger.info("rag_collection_dropped", run_id=run.id, reason=run.status)
            run.collection_name = None
        await db.commit()

        if startup:
            referenced = set(
                (
                    await db.execute(
                        select(RagIngestionRun.collection_name).where(
                            RagIngestionRun.collection_name.is_not(None)
                        )
                    )
                ).scalars()
            )
            names = await chroma.list_collection_names("qna_", timeout=CHROMA_TIMEOUT_S)
            for name in itertools.filterfalse(referenced.__contains__, names):
                await chroma.drop_collection(name, timeout=CHROMA_TIMEOUT_S)
                logger.info("rag_collection_dropped", name=name, reason="unreferenced")


async def startup() -> None:
    """Startup recovery and GC. Best effort: the board must start even when
    Chroma is down (§11)."""
    try:
        await collect_garbage(startup=True)
    except Exception:
        logger.exception("rag_startup_gc_error")


async def shutdown() -> None:
    await queue.stop()
