"""Repos: upload, list and status (spec: API; workplan §4.4, B-3).

    POST /repos        multipart course_id + file (.zip) -> 202 {"id", "status": "queued"}
    GET  /repos        the caller's repos with status, counts and band counts
    GET  /repos/{id}   status, F5 error, file count and the scrub report (counts, never secrets)

Upload checks, in order: the caller is a student enrolled as a student in ``course_id`` (403);
the body is at most 20 MB, refused from Content-Length before it is read when the header says
so, and always while copying (413); then the zip's central directory passes
``app.ingest.unzip.check_zip`` (spec 2,000 files, F16 10,000 entries, F9 paths and symlinks,
duplicates, encryption, corrupt zips: 400 with the same codes the worker would use). The
uncompressed-size guard (F9, 100 MB) needs the data, so the worker checks it.

The zip is written to a temporary file in ``UPLOAD_DIR`` and moved to ``UPLOAD_DIR/<id>.zip``
(``app.ingest.storage``, the worker's rule) before the ``queued`` row is committed, so the
worker never claims a repo whose zip isn't there yet. The uploaded file name is used only for
the repo's display name, never for a path.

Auth comes from Vincent's ``app.auth.deps`` (V-2) and band counts from ``app.mastery`` (V-4),
called with their workplan §4.2 signatures. Until V-4 lands, band counts are all zero.
Errors are ``{"detail", "code"}``.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.deps import current_user, get_owned_repo
from app.config import get_settings
from app.db import get_db
from app.ingest.storage import upload_path
from app.ingest.unzip import MB, Limits, UnzipError, check_zip
from app.models import (
    Band,
    Course,
    CourseRole,
    Enrollment,
    Feature,
    Repo,
    RepoFile,
    RepoStatus,
    ReviewSession,
    Role,
    User,
)

MAX_ZIP_BYTES = Limits().max_zip_bytes  # spec: 20 MB
# Multipart framing and the course_id field around the file; generous, it only decides when
# the Content-Length header alone is enough to refuse.
MULTIPART_SLACK = 64 * 1024
COPY_CHUNK = 1024 * 1024
MAX_NAME = 255
BANDS = [b.value for b in Band]


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def _too_large() -> ApiError:
    return ApiError(
        413, "zip_too_large", f"The zip is over {MAX_ZIP_BYTES / MB:.0f} MB, the upload limit."
    )


class _Route(APIRoute):
    """Turns ApiError into the shared ``{"detail", "code"}`` error body. For an endpoint with a
    ``max_body_bytes`` attribute, a Content-Length over it is refused before the body is read."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()
        limit = getattr(self.endpoint, "max_body_bytes", None)

        async def wrapped(request: Request) -> Response:
            try:
                if limit is not None:
                    length = request.headers.get("content-length", "")
                    if length.isdigit() and int(length) > limit:
                        raise _too_large()
                return await handler(request)
            except ApiError as exc:
                body = {"detail": exc.detail, "code": exc.code}
                return JSONResponse(status_code=exc.status, content=body)

        return wrapped


router = APIRouter(route_class=_Route, tags=["repos"])


# --- helpers ---------------------------------------------------------------------------------


def _require_student(user: User) -> None:
    if user.role != Role.student:
        raise ApiError(403, "students_only", "Only students upload and practise repos.")


def _utc(value: datetime) -> str:
    # The database stores naive UTC (CURRENT_TIMESTAMP); say so, so browsers don't read it as
    # local time.
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def repo_name(filename: str | None) -> str:
    """Display name from the uploaded file name: last path part, without ``.zip``, control
    characters removed, at most 255 characters. Never used as a path."""
    name = re.split(r"[\\/]", filename or "")[-1]
    if name.lower().endswith(".zip"):
        name = name[:-4]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:MAX_NAME] or "repo"


def band_counts(db: Session, user_id: int, repo_id: int) -> dict[str, int]:
    """V-4's ``app.mastery.band_counts`` (§4.2), with every band present; zeros until it
    lands."""
    try:
        from app.mastery import band_counts as real
    except ImportError:
        counts: dict[str, int] = {}
    else:
        counts = real(db, user_id, repo_id) or {}
    return {band: int(counts.get(band, 0)) for band in BANDS}


def _error_json(error: dict | None) -> dict[str, Any]:
    error = error or {}
    return {"fatal": error.get("fatal"), "parse_errors": list(error.get("parse_errors") or [])}


async def _save_upload(file: UploadFile, upload_dir: Path) -> Path:
    """Copy the upload to a temporary file in ``upload_dir``, stopping past 20 MB."""
    upload_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=upload_dir)
    part = Path(name)
    total = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(COPY_CHUNK):
                total += len(chunk)
                if total > MAX_ZIP_BYTES:
                    raise _too_large()
                out.write(chunk)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return part


# --- endpoints -------------------------------------------------------------------------------


@router.post("/repos", status_code=202)
async def create_repo(
    course_id: int = Form(ge=1),
    file: UploadFile = File(),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_student(user)
    enrolled = db.scalar(
        select(Enrollment).where(
            Enrollment.course_id == course_id,
            Enrollment.user_id == user.id,
            Enrollment.course_role == CourseRole.student,
        )
    )
    if enrolled is None:
        raise ApiError(403, "not_enrolled", "You can only upload to a course you are enrolled in.")

    upload_dir = Path(get_settings().UPLOAD_DIR)
    part = await _save_upload(file, upload_dir)
    try:
        try:
            check_zip(part)
        except UnzipError as exc:
            raise ApiError(400, exc.code, str(exc)) from exc

        repo = Repo(
            owner_id=user.id,
            course_id=course_id,
            name=repo_name(file.filename),
            status=RepoStatus.queued,
        )
        db.add(repo)
        db.flush()  # the id names the file
        final = upload_path(repo.id, upload_dir)
        os.replace(part, final)
        try:
            db.commit()
        except BaseException:
            final.unlink(missing_ok=True)
            raise
    except BaseException:
        db.rollback()
        part.unlink(missing_ok=True)
        raise
    return {"id": repo.id, "status": RepoStatus.queued.value}


# A Content-Length this large can't hold a zip within the limit (checked in _Route).
create_repo.max_body_bytes = MAX_ZIP_BYTES + MULTIPART_SLACK


@router.get("/repos")
def list_repos(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    _require_student(user)
    features = (
        select(Feature.repo_id, func.count(Feature.id).label("n"))
        .group_by(Feature.repo_id)
        .subquery()
    )
    sessions = (
        select(ReviewSession.repo_id, func.count(ReviewSession.id).label("n"))
        .where(ReviewSession.user_id == user.id)
        .group_by(ReviewSession.repo_id)
        .subquery()
    )
    rows = db.execute(
        select(Repo, Course, features.c.n, sessions.c.n)
        .join(Course, Course.id == Repo.course_id)
        .outerjoin(features, features.c.repo_id == Repo.id)
        .outerjoin(sessions, sessions.c.repo_id == Repo.id)
        .where(Repo.owner_id == user.id)
        .order_by(Repo.uploaded_at.desc(), Repo.id.desc())
    ).all()
    return [
        {
            "id": repo.id,
            "name": repo.name,
            "course": {"id": course.id, "code": course.code, "term": course.term},
            "status": repo.status.value,
            "file_count": repo.file_count,
            "feature_count": n_features or 0,
            "session_count": n_sessions or 0,
            "uploaded_at": _utc(repo.uploaded_at),
            "band_counts": band_counts(db, user.id, repo.id),
        }
        for repo, course, n_features, n_sessions in rows
    ]


@router.get("/repos/{repo_id}")
def get_repo(repo: Repo = Depends(get_owned_repo), db: Session = Depends(get_db)) -> dict[str, Any]:
    scrub = db.execute(
        select(RepoFile.path, RepoFile.redaction_count)
        .where(RepoFile.repo_id == repo.id, RepoFile.redaction_count > 0)
        .order_by(RepoFile.path)
    ).all()
    return {
        "id": repo.id,
        "name": repo.name,
        "status": repo.status.value,
        "error": _error_json(repo.error),
        "file_count": repo.file_count,
        "scrub": [{"path": path, "redaction_count": count} for path, count in scrub],
    }
