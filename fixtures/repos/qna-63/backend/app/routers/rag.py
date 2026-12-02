"""
RAG routes under /api/courses/{course_id}/rag/ (docs/design-rag.md §13).

Every route depends on `require_rag_member` or `require_rag_staff`, never on
`require_course_member` / `require_course_staff` directly: those give a global
ADMIN the STAFF role without looking the course up, and the wrappers add the
404 for a course that doesn't exist. A guard test
(tests/unit/test_rag_route_guards.py) keeps every new route on a wrapper.
The one exception is `GET view`, which is authorized by its ticket (§9.4).

All routes commit explicitly before returning (routers/README.md gotcha 1).
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Annotated, Literal

import structlog
from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..common.dependencies import CourseMember, require_course_member
from ..common.exceptions import (
    ForbiddenError,
    NotFoundError,
    PayloadTooLargeError,
    QnaError,
)
from ..common.uploads import read_upload_capped
from ..config import settings
from ..database import get_db
from ..models.rag import RagFile, RagIngestionProfile, RagIngestionRun
from ..redis_client import get_redis
from ..services import qa_service
from ..services.rag import file_tickets, ingestion, pipeline, viewer
from ..services.rag import status as status_service
from ..services.rag import profiles as profile_service
from ..services.rag import resources as resource_service
from ..schemas.rag import (
    CompareChunk,
    CompareMetrics,
    CompareRequest,
    CompareResponse,
    ProfileCreate,
    ProfileUpdate,
    RagResourceCreate,
    ResyncRequest,
    StaffFileTicketRequest,
)
from ..services.rag.fetch import FetchError
from ..services.rag.net_safety import UrlNotAllowed
from ..services.rag.repo import CloneError, clone_snapshot, parse_project_path
from ..services.rag.resources import SnapshotContent
from ..services.rag.uploads import (
    ParsedUpload,
    UploadRejected,
    parse_folder,
    parse_single_file,
    parse_zip,
)

logger = structlog.get_logger()

router = APIRouter(prefix="/courses/{course_id}/rag", tags=["rag"])


async def require_rag_member(
    course_id: int,
    member: Annotated[CourseMember, Depends(require_course_member)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> CourseMember:
    """Course membership, then the course must exist: 404 for every caller,
    admins included (§13)."""
    await qa_service.get_course(db, course_id)
    return member


async def require_rag_staff(
    member: Annotated[CourseMember, Depends(require_rag_member)],
) -> CourseMember:
    if member.course_role != "STAFF":
        raise ForbiddenError("Course staff access required")
    return member


StaffMember = Annotated[CourseMember, Depends(require_rag_staff)]
Member = Annotated[CourseMember, Depends(require_rag_member)]
Db = Annotated[AsyncSession, Depends(get_db)]
ResourceType = Literal["syllabus", "schedule", "repository"]


def _upload_error(exc: UploadRejected) -> QnaError:
    return QnaError(f"UPLOAD_{exc.code.upper()}", exc.message, 422)


async def _parse_upload(
    resource_type: str, file: UploadFile | None, files: list[UploadFile] | None
) -> ParsedUpload:
    """A single file or a zip (`file`), or a folder (`files`), within the
    request cap (§8.2)."""
    try:
        if (file is None) == (not files):
            raise UploadRejected(
                "bad_shape", "Send either one file or a zip, or the files of a folder"
            )
        if file is not None:
            data = await read_upload_capped(file, settings.UPLOAD_MAX_REQUEST_BYTES)
            name = file.filename or ""
            if name.lower().endswith(".zip"):
                return parse_zip(resource_type, data)
            return parse_single_file(resource_type, name, data)
        entries, total = [], 0
        for f in files:
            data = await read_upload_capped(f, settings.UPLOAD_MAX_REQUEST_BYTES)
            total += len(data)
            if total > settings.UPLOAD_MAX_REQUEST_BYTES:
                raise PayloadTooLargeError("The upload is over the request size limit")
            entries.append((f.filename or "", data))
        return parse_folder(resource_type, entries)
    except UploadRejected as exc:
        raise _upload_error(exc) from None


async def _fetch_web(url: str) -> SnapshotContent:
    """Fetch a page through the SSRF guard (§8.2). A URL that isn't allowed
    is the request's fault (422); a failed fetch is the remote side's (502)."""
    try:
        return await resource_service.fetch_web_snapshot(url)
    except UrlNotAllowed as exc:
        raise QnaError("URL_NOT_ALLOWED", str(exc), 422) from None
    except FetchError as exc:
        logger.warning("rag_fetch_failed", code=exc.code)
        code = exc.code.removeprefix("fetch_").upper()
        raise QnaError(f"FETCH_{code}", "The page could not be fetched", 502) from None


# A clone the request can't fix by retrying is 422; a remote failure is 502.
_CLONE_422 = frozenset({"clone_too_large", "too_many_files", "no_supported_files"})


async def _clone(project_path: str) -> SnapshotContent:
    try:
        return await clone_snapshot(project_path)
    except CloneError as exc:
        code = exc.code.removeprefix("clone_").upper()
        status = 422 if exc.code in _CLONE_422 else 502
        raise QnaError(
            f"CLONE_{code}", "The repository could not be cloned", status
        ) from None


async def _fetch_or_clone(resource_type: str, url: str, project_path: str | None):
    if resource_type == "repository":
        return await _clone(project_path)
    return await _fetch_web(url)


async def _reingest_target(db, course_id: int, name: str | None):
    """The profile to re-ingest into after a new snapshot: the named one
    (404 before anything is stored), else the course's active one, else none."""
    if name:
        return await profile_service.get_profile(db, course_id, name)
    active_id = await profile_service.active_profile_id(db, course_id)
    return await db.get(RagIngestionProfile, active_id) if active_id else None


async def _snapshot_and_reingest(db, resource, content, profile) -> dict:
    """Store the snapshot (committed first, so it's kept whatever happens
    next), then queue the re-ingest. A refused run is 409, with the
    snapshot already current (§8.1)."""
    await resource_service.add_snapshot(db, resource, content)
    await db.commit()
    run = None
    if profile is not None:
        try:
            run = await ingestion.start_run(db, profile)
        except QnaError as exc:
            raise QnaError(
                exc.code,
                f"The new snapshot was stored, but re-ingestion was refused: {exc.message}",
                exc.status_code,
            ) from None
    [out] = await resource_service.serialize_resources(db, [resource])
    out["ingest_run"] = (
        profile_service.serialize_run(run, profile.name) if run else None
    )
    return out


def _content(parsed: ParsedUpload) -> SnapshotContent:
    return SnapshotContent(parsed.files, parsed.source_ref, parsed.skipped)


# ---------------------------------------------------------------------------
# Resources
# ---------------------------------------------------------------------------


@router.post("/resources", status_code=201)
async def register_url_resource(
    course_id: int, body: RagResourceCreate, member: StaffMember, db: Db
):
    """Register a URL resource and fetch or clone its first snapshot,
    synchronously (§8.1)."""
    project_path = None
    if body.type == "repository":
        try:
            project_path = parse_project_path(body.url, settings.GITLAB_HOST)
        except UrlNotAllowed as exc:
            raise QnaError("URL_NOT_ALLOWED", str(exc), 422) from None
    content = await _fetch_or_clone(body.type, body.url, project_path)
    resource = await resource_service.create_resource(
        db,
        course_id=course_id,
        user_id=member.user.id,
        type_=body.type,
        origin="url",
        display_name=body.display_name,
        url=body.url,
        project_path=project_path,
    )
    await resource_service.add_snapshot(db, resource, content)
    await db.commit()
    [out] = await resource_service.serialize_resources(db, [resource])
    return out


@router.post("/resources/{resource_id}/resync", status_code=201)
async def resync_resource(
    course_id: int,
    resource_id: int,
    member: StaffMember,
    db: Db,
    body: ResyncRequest | None = None,
):
    """Re-fetch or re-clone a URL resource into a new current snapshot, then
    re-ingest into {profile} or the course's active profile (§8.1)."""
    resource = await resource_service.get_resource(db, course_id, resource_id)
    if resource.origin != "url":
        raise QnaError(
            "CONFLICT",
            "Only URL-origin resources can be re-synced; upload instead",
            409,
        )
    profile = await _reingest_target(db, course_id, body.profile if body else None)
    content = await _fetch_or_clone(resource.type, resource.url, resource.project_path)
    return await _snapshot_and_reingest(db, resource, content, profile)


@router.get("/resources")
async def list_resources(course_id: int, member: StaffMember, db: Db):
    return await resource_service.serialize_resources(
        db, await resource_service.list_resources(db, course_id)
    )


@router.post("/resources/upload", status_code=201)
async def upload_resource(
    course_id: int,
    member: StaffMember,
    db: Db,
    type: Annotated[ResourceType, Form()],
    display_name: Annotated[str, Form(min_length=1, max_length=255)],
    file: Annotated[UploadFile | None, File()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
):
    """Upload fallback: one file, a zip (any type) or a folder (repositories)."""
    parsed = await _parse_upload(type, file, files)
    resource = await resource_service.create_resource(
        db,
        course_id=course_id,
        user_id=member.user.id,
        type_=type,
        origin="upload",
        display_name=display_name,
    )
    await resource_service.add_snapshot(db, resource, _content(parsed))
    await db.commit()
    [out] = await resource_service.serialize_resources(db, [resource])
    return out


@router.post("/resources/{resource_id}/upload", status_code=201)
async def reupload_resource(
    course_id: int,
    resource_id: int,
    member: StaffMember,
    db: Db,
    file: Annotated[UploadFile | None, File()] = None,
    files: Annotated[list[UploadFile] | None, File()] = None,
    profile: Annotated[str | None, Form(min_length=1, max_length=50)] = None,
):
    """A new current snapshot for an upload-origin resource, then re-ingest
    into {profile} or the course's active profile (§8.1)."""
    resource = await resource_service.get_resource(db, course_id, resource_id)
    if resource.origin != "upload":
        raise QnaError(
            "CONFLICT",
            "Only upload-origin resources take uploads; re-sync instead",
            409,
        )
    target = await _reingest_target(db, course_id, profile)
    parsed = await _parse_upload(resource.type, file, files)
    return await _snapshot_and_reingest(db, resource, _content(parsed), target)


@router.post("/resources/{resource_id}/archive")
async def archive_resource(
    course_id: int, resource_id: int, member: StaffMember, db: Db
):
    resource = await resource_service.get_resource(db, course_id, resource_id)
    await resource_service.set_archived(db, resource, True)
    await db.commit()
    [out] = await resource_service.serialize_resources(db, [resource])
    return out


@router.post("/resources/{resource_id}/unarchive")
async def unarchive_resource(
    course_id: int, resource_id: int, member: StaffMember, db: Db
):
    resource = await resource_service.get_resource(db, course_id, resource_id)
    await resource_service.set_archived(db, resource, False)
    await db.commit()
    [out] = await resource_service.serialize_resources(db, [resource])
    return out


# ---------------------------------------------------------------------------
# Profiles (§8.6)
# ---------------------------------------------------------------------------


async def _profile_out(db, course_id, profile):
    [out] = await profile_service.serialize_profiles(db, course_id, [profile])
    return out


@router.get("/profiles")
async def list_profiles(course_id: int, member: StaffMember, db: Db):
    profiles = await profile_service.list_profiles(db, course_id)
    return await profile_service.serialize_profiles(db, course_id, profiles)


@router.post("/profiles", status_code=201)
async def create_profile(
    course_id: int, body: ProfileCreate, member: StaffMember, db: Db
):
    """Create an immutable profile; the model must be in the registry and
    served by Infinity right now."""
    profile = await profile_service.create_profile(db, course_id, body)
    await db.commit()
    return await _profile_out(db, course_id, profile)


@router.patch("/profiles/{name}")
async def update_profile(
    course_id: int, name: str, body: ProfileUpdate, member: StaffMember, db: Db
):
    profile = await profile_service.get_profile(db, course_id, name)
    profile.default_threshold = body.default_threshold
    await db.commit()
    return await _profile_out(db, course_id, profile)


@router.post("/profiles/{name}/activate")
async def activate_profile(course_id: int, name: str, member: StaffMember, db: Db):
    """Make a ready profile the course's live profile."""
    profile = await profile_service.get_profile(db, course_id, name)
    await profile_service.activate(db, profile)
    await db.commit()
    return await _profile_out(db, course_id, profile)


# ---------------------------------------------------------------------------
# Ingestion runs (§8.6)
# ---------------------------------------------------------------------------


@router.post("/profiles/{name}/ingest", status_code=202)
async def ingest_profile(course_id: int, name: str, member: StaffMember, db: Db):
    """Queue a run over the current non-archived snapshots plus historical
    Q&A. 409 when the profile has a run in flight, the queue is full, or the
    profile is at its retired-collection cap."""
    profile = await profile_service.get_profile(db, course_id, name)
    run = await ingestion.start_run(db, profile)
    return profile_service.serialize_run(run, profile.name)


@router.get("/runs/{run_id}")
async def get_run(course_id: int, run_id: int, member: StaffMember, db: Db):
    row = (
        await db.execute(
            select(RagIngestionRun, RagIngestionProfile.name)
            .join(
                RagIngestionProfile,
                RagIngestionProfile.id == RagIngestionRun.profile_id,
            )
            .where(
                RagIngestionRun.id == run_id, RagIngestionProfile.course_id == course_id
            )
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Run not found")
    return profile_service.serialize_run(*row)


@router.get("/status")
async def rag_status(course_id: int, member: StaffMember, db: Db):
    """Staff only (§11): service up/down, served and pulled models, this
    course's profiles and the effective pipeline settings. No service URLs,
    error text or credentials."""
    return await status_service.service_status(db, course_id)


# ---------------------------------------------------------------------------
# Compare (T6 fixed contract, §10)
# ---------------------------------------------------------------------------

# (error class, status, code, message), checked in order (§10.2): the first
# matching class wins, so subclasses come before their parents and the
# PipelineError catch-all is last. Messages are fixed text, never request
# content or service error detail.
_COMPARE_ERRORS: tuple[tuple[type[pipeline.PipelineError], int, str, str], ...] = (
    (pipeline.ModelUnavailable, 422, "MODEL_UNAVAILABLE",
     "The generation model is not pulled in Ollama; no fallback is used"),
    (pipeline.PromptTooLong, 422, "PROMPT_TOO_LONG",
     "The system prompt and question leave no room in the model's context"),
    (pipeline.ProfileNotFound, 404, "PROFILE_NOT_FOUND",
     "Ingestion profile not found in this course"),
    (pipeline.ProfileNotReady, 409, "PROFILE_NOT_READY",
     "The ingestion profile has no successful run"),
    (pipeline.EmbeddingModelUnavailable, 503, "EMBEDDING_MODEL_UNAVAILABLE",
     "The profile's embedding model is not served"),
    (pipeline.CollectionGone, 503, "COLLECTION_GONE",
     "The profile's active collection is missing; re-ingest it"),
    (pipeline.GenerationBusy, 503, "BUSY",
     "The generation slot stayed busy; try again"),
    (pipeline.PipelineError, 503, "AI_UNAVAILABLE",
     "An AI service is unavailable or timed out"),
)  # fmt: skip


def _compare_error(exc: pipeline.PipelineError) -> QnaError:
    for cls, status, code, message in _COMPARE_ERRORS:
        if isinstance(exc, cls):
            return QnaError(code, message, status)
    raise AssertionError("unreachable: PipelineError is the last entry")


@router.post("/compare", response_model=CompareResponse)
async def compare(course_id: int, body: CompareRequest, member: StaffMember, db: Db):
    """A dry run of the shared pipeline with the request's profile, threshold,
    literal system prompt and generation model (§10). Writes nothing: no
    question, post, attempt, run or collection, and no live default changes.
    Unmatched questions skip generation and return `answer: null`."""
    # The guards' reads left this request's session in a transaction. End it
    # and return its connection now: the pipeline reads in its own short
    # sessions, and nothing may stay open while Ollama runs (§7).
    await db.close()
    cfg = pipeline.PipelineConfig(
        ingestion_profile=body.ingestion_profile,
        similarity_threshold=body.similarity_threshold,
        system_prompt=body.system_prompt,
        generation_model=body.generation_model,
    )
    try:
        async with asyncio.timeout(settings.COMPARE_DEADLINE_S):
            result = await pipeline.answer(
                course_id, body.question, cfg, pipeline.Mode.COMPARE
            )
    except pipeline.PipelineError as exc:
        logger.warning("rag_compare_failed", course_id=course_id, code=exc.code)
        raise _compare_error(exc) from None
    except TimeoutError:
        logger.warning("rag_compare_failed", course_id=course_id, code="deadline")
        raise QnaError(
            "COMPARE_TIMEOUT", "The comparison did not finish in time", 504
        ) from None
    return CompareResponse(
        matched=result.matched,
        retrieved_chunks=[
            CompareChunk(
                resource_type=c.resource_type,
                source_url=c.source_url,
                similarity_score=c.similarity_score,
                text=c.text,
            )
            for c in result.candidates
        ],
        answer=result.answer,
        metrics=CompareMetrics(**asdict(result.metrics)),
    )


# --- Citation tickets and the file viewer (§9.4) ---------------------------------


@router.post("/citations/{citation_id}/ticket")
async def mint_citation_ticket(
    course_id: int, citation_id: int, member: Member, db: Db
):
    """Any course member: a single-use ticket for one cited app-served file.

    404 for a citation outside this course, a non-file citation, or a hidden
    AI post's citation when the caller's effective role isn't STAFF (§6.10).
    """
    view_url = await file_tickets.mint_citation_ticket(
        db,
        await get_redis(),
        course_id=course_id,
        citation_id=citation_id,
        user_id=member.user.id,
        viewer_is_staff=member.course_role == "STAFF",
    )
    # Never log the ticket itself.
    logger.info("citation_ticket_minted", course_id=course_id, citation_id=citation_id)
    return {"view_url": view_url}


@router.post("/resources/{resource_id}/files/ticket")
async def mint_file_ticket(
    course_id: int,
    resource_id: int,
    body: StaffFileTicketRequest,
    member: StaffMember,
    db: Db,
):
    """Staff only: a ticket for any snapshot's file, including the sandboxed
    `original` HTML view (§9.4). Redeemed through the same `GET view`."""
    view_url = await file_tickets.mint_file_ticket(
        db,
        await get_redis(),
        course_id=course_id,
        resource_id=resource_id,
        snapshot_id=body.snapshot_id,
        path=body.path,
        view=body.view,
        user_id=member.user.id,
    )
    logger.info(
        "file_ticket_minted",
        course_id=course_id,
        resource_id=resource_id,
        snapshot_id=body.snapshot_id,
        view=body.view,
    )
    return {"view_url": view_url}


def _secure_cookie(request: Request) -> bool:
    """`Secure` only when the browser used HTTPS (§9.4, v0.7): our nginx sets
    X-Forwarded-Proto; FILE_VIEW_COOKIE_SECURE overrides."""
    if settings.FILE_VIEW_COOKIE_SECURE is not None:
        return settings.FILE_VIEW_COOKIE_SECURE
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    return proto.split(",")[0].strip().lower() == "https"


@router.get("/view")
async def view_file(
    course_id: int,
    request: Request,
    db: Db,
    ticket: str = Query("", max_length=64),
):
    """Redeem a ticket, or reuse its view session (no Bearer: the ticket is
    the credential). Membership and the course are re-checked every time, and
    every failure is the same 404."""
    grant = await file_tickets.redeem(
        await get_redis(), course_id=course_id, ticket=ticket, cookies=request.cookies
    )
    payload = grant.payload
    if not await file_tickets.still_member(
        db, payload["user_id"], course_id, require_staff=bool(payload.get("staff_only"))
    ):
        raise NotFoundError("Not found")
    file = (
        await db.execute(
            select(RagFile).where(
                RagFile.snapshot_id == payload["snapshot_id"],
                RagFile.path == payload["path"],
            )
        )
    ).scalar_one_or_none()
    if file is None:
        raise NotFoundError("Not found")
    response = viewer.render(
        payload["view"],
        file.path,
        file.content,
        file.content_type,
        lines=payload.get("lines"),
    )
    if grant.new_cookie:
        name, value = grant.new_cookie
        response.set_cookie(
            name,
            value,
            max_age=settings.FILE_VIEW_SESSION_S,
            path=file_tickets.view_path(course_id),
            httponly=True,
            samesite="strict",
            secure=_secure_cookie(request),
        )
    return response
