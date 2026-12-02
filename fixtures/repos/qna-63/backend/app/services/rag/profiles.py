"""
Ingestion profiles (docs/design-rag.md §8.6).

A profile is an immutable ingestion configuration: a name always means one
embedding model, one set of prefixes and one chunking config, which keeps
eval/configs.json reproducible. Only `default_threshold` can change, because
calibration (§12) needs an ingested profile and it changes nothing stored in
Chroma. A profile is *ready* once a run has succeeded (`active_run_id`).
Callers commit.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ...common.exceptions import ConflictError, NotFoundError, QnaError
from ...config import settings
from ...models.rag import RagCourseSettings, RagIngestionProfile, RagIngestionRun
from ...schemas.rag import ProfileCreate
from .clients import infinity
from .tokenization import EMBEDDING_MODELS, content_limit

INFINITY_CHECK_TIMEOUT_S = 10.0


async def served_models() -> list[str]:
    """Models Infinity serves now. Infinity answers an unknown model name
    with 200 when it serves a single model (§17.1), so an embed call proves
    nothing: the list is the only check."""
    try:
        return await infinity.list_models(timeout=INFINITY_CHECK_TIMEOUT_S)
    except infinity.InfinityError:
        raise QnaError(
            "INFINITY_UNAVAILABLE", "The embedding service is unavailable", 503
        ) from None


async def create_profile(
    db: AsyncSession, course_id: int, body: ProfileCreate
) -> RagIngestionProfile:
    model = EMBEDDING_MODELS.get(body.embedding_model)
    if model is None:
        raise QnaError("UNKNOWN_MODEL", "This embedding model is not supported", 422)
    limit = content_limit(model.id)
    for spec in (body.chunking.syllabus, body.chunking.schedule,
                 body.chunking.repo_markdown, body.chunking.repo_pdf):  # fmt: skip
        if not 0 <= spec.overlap < spec.size <= limit:
            raise QnaError(
                "BAD_CHUNKING",
                f"Each type needs 0 <= overlap < size <= {limit} for this model",
                422,
            )
    if model.id not in await served_models():
        raise QnaError(
            "MODEL_NOT_SERVED", "The embedding service doesn't serve this model", 422
        )

    profile = RagIngestionProfile(
        course_id=course_id,
        name=body.name,
        embedding_model=model.id,
        query_instruction=(
            model.query_instruction
            if body.query_instruction is None
            else body.query_instruction
        ),
        document_prefix=(
            model.document_prefix
            if body.document_prefix is None
            else body.document_prefix
        ),
        chunking=body.chunking.model_dump(),
        default_threshold=(
            settings.RAG_DEFAULT_THRESHOLD
            if body.default_threshold is None
            else body.default_threshold
        ),
    )
    db.add(profile)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise ConflictError("A profile with this name already exists") from None
    await db.refresh(profile)
    return profile


async def get_profile(
    db: AsyncSession, course_id: int, name: str
) -> RagIngestionProfile:
    result = await db.execute(
        select(RagIngestionProfile).where(
            RagIngestionProfile.course_id == course_id, RagIngestionProfile.name == name
        )
    )
    profile = result.scalar_one_or_none()
    if profile is None:
        raise NotFoundError("Profile not found")
    return profile


async def active_profile_id(db: AsyncSession, course_id: int) -> int | None:
    row = await db.get(RagCourseSettings, course_id)
    return row.active_profile_id if row else None


async def activate(db: AsyncSession, profile: RagIngestionProfile) -> None:
    """Make a ready profile the course's live profile."""
    if profile.active_run_id is None:
        raise ConflictError("The profile has no successful ingestion run yet")
    row = await db.get(RagCourseSettings, profile.course_id)
    if row is None:
        db.add(
            RagCourseSettings(course_id=profile.course_id, active_profile_id=profile.id)
        )
    else:
        row.active_profile_id = profile.id
    await db.flush()


def serialize_run(run: RagIngestionRun, profile_name: str) -> dict[str, Any]:
    return {
        "id": run.id,
        "profile": profile_name,
        "status": run.status,
        "error_code": run.error_code,
        "collection_name": run.collection_name,
        "source_refs": run.source_refs,
        "counts": run.counts,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "retired_at": run.retired_at,
    }


async def serialize_profiles(
    db: AsyncSession, course_id: int, profiles: list[RagIngestionProfile]
) -> list[dict[str, Any]]:
    """Profiles with ready/active state and the active run, so staff can
    compare the runs' source_refs side by side (§8.6)."""
    run_ids = [p.active_run_id for p in profiles if p.active_run_id]
    runs = {}
    if run_ids:
        result = await db.execute(
            select(RagIngestionRun).where(RagIngestionRun.id.in_(run_ids))
        )
        runs = {r.id: r for r in result.scalars()}
    live = await active_profile_id(db, course_id)
    return [
        {
            "name": p.name,
            "embedding_model": p.embedding_model,
            "query_instruction": p.query_instruction,
            "document_prefix": p.document_prefix,
            "chunking": p.chunking,
            "default_threshold": p.default_threshold,
            "ready": p.active_run_id is not None,
            "active": p.id == live,
            "active_run": serialize_run(runs[p.active_run_id], p.name)
            if p.active_run_id in runs
            else None,
            "created_at": p.created_at,
        }
        for p in profiles
    ]


async def list_profiles(db: AsyncSession, course_id: int) -> list[RagIngestionProfile]:
    result = await db.execute(
        select(RagIngestionProfile)
        .where(RagIngestionProfile.course_id == course_id)
        .order_by(RagIngestionProfile.id)
    )
    return list(result.scalars())
