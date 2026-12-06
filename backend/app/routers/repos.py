"""Repos: upload, status, Feature Graph and files (spec: API; workplan §4.4, B-3 and B-6).

    POST   /repos                          multipart course_id + file (.zip) -> 202 queued
    GET    /repos                          the caller's repos with status and band counts
    GET    /repos/{id}                     status, F5 error, file count, scrub report (counts)
    DELETE /repos/{id}                     the repo and everything derived from it -> 204
    POST   /repos/{id}/spec                multipart file: the assignment spec, <= 50 KB UTF-8
    GET    /repos/{id}/features            features with their entry point and node count
    GET    /repos/{id}/features/{fid}/graph   nodes (F2 bands) and edges; summary gated (F3)
    GET    /repos/{id}/files/{fid}?start&end  cited lines, through B-2's get_lines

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

Every ``/repos/{id}/...`` route goes through ``get_owned_repo`` (404 for anyone else's repo), and
a feature or file id is looked up inside that repo only, so another repo's id is also a 404.

Feature Graph rules (workplan §3):
* F2: a node's ``band`` is the band of the owner's latest scored answer (``band`` not NULL) on a
  question whose ``symbol_id`` is that node, else ``not_yet``.
* F3: the feature's model ``summary`` is returned only once the owner has at least one scored
  answer on a question of that feature. Nodes carry no model text.
* An edge whose callee is not a node of the feature (``callee_id`` NULL: unresolved) has
  ``target: null`` and is drawn dashed to a ghost node labelled ``callee_text``.
* Labels are not stored: an entry point's label comes from ``app.ai.retrieval.entry_label``
  (the same label the naming prompt saw, e.g. ``POST /plan``); other nodes show their name
  (``Class.method`` for methods).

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

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.types import Message

from app.ai.retrieval import FileTexts, entry_label
from app.auth.deps import current_user, get_owned_repo
from app.config import get_settings
from app.db import get_db
from app.graph.citations import CitationError, get_lines
from app.ingest.scrub import scrub_file
from app.ingest.storage import upload_path
from app.ingest.unzip import MB, Limits, UnzipError, check_zip, decode_text
from app.models import (
    Answer,
    AssignmentSpec,
    Band,
    CallEdge,
    Course,
    CourseRole,
    Enrollment,
    Feature,
    FeatureSymbol,
    Question,
    Repo,
    RepoFile,
    RepoStatus,
    ReviewSession,
    Role,
    Symbol,
    SymbolKind,
    User,
)

MAX_ZIP_BYTES = Limits().max_zip_bytes  # spec: 20 MB
# Multipart framing and the course_id field around the file; generous, it only decides when
# the Content-Length header alone is enough to refuse.
MULTIPART_SLACK = 64 * 1024
COPY_CHUNK = 1024 * 1024
MAX_NAME = 255
BANDS = [b.value for b in Band]
MAX_SPEC_BYTES = 50 * 1024  # spec: assignment spec text <= 50 KB
MAX_FILE_LINES = 500  # one files request; citations are a few lines
BUSY = (RepoStatus.scrubbing, RepoStatus.parsing)


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def _too_large() -> ApiError:
    return ApiError(
        413, "zip_too_large", f"The zip is over {MAX_ZIP_BYTES / MB:.0f} MB, the upload limit."
    )


class _BodyTooLarge(HTTPException):
    """Raised from inside the request body stream. FastAPI's body parser turns other errors
    into a 400 but passes HTTPException through, so ``_Route`` can answer with the endpoint's
    own ``too_large`` error."""

    def __init__(self) -> None:
        super().__init__(status_code=413)


def _capped(request: Request, limit: int) -> Request:
    """The same request, with a body stream that stops once more than ``limit`` bytes have
    arrived. This covers bodies without a Content-Length (chunked transfer), which the
    multipart parser would otherwise spool to disk in full before the endpoint runs."""
    receive = request.receive
    seen = 0

    async def counting() -> Message:
        nonlocal seen
        message = await receive()
        if message["type"] == "http.request":
            seen += len(message.get("body", b""))
            if seen > limit:
                raise _BodyTooLarge()
        return message

    return Request(request.scope, counting)


class _Route(APIRoute):
    """Turns ApiError into the shared ``{"detail", "code"}`` error body. For an endpoint with a
    ``max_body_bytes`` attribute, a body over it is refused with the endpoint's ``too_large``
    error: from the Content-Length before anything is read, and otherwise (chunked transfer)
    as soon as the bytes received pass the limit."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()
        limit = getattr(self.endpoint, "max_body_bytes", None)
        too_large = getattr(self.endpoint, "too_large", _too_large)

        async def wrapped(request: Request) -> Response:
            try:
                if limit is not None:
                    length = request.headers.get("content-length", "")
                    if length.isdigit() and int(length) > limit:
                        raise too_large()
                    request = _capped(request, limit)
                return await handler(request)
            except _BodyTooLarge:
                exc = too_large()
                body = {"detail": exc.detail, "code": exc.code}
                return JSONResponse(status_code=exc.status, content=body)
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


# --- B-6: delete, assignment spec ------------------------------------------------------------


def locked_repo_query(repo_id: int):
    """The repo row, locked until commit and re-read from the database (not the identity map).
    The worker's claim (``SELECT ... FOR UPDATE SKIP LOCKED``) then either holds the lock first,
    so this waits and sees ``scrubbing``, or skips the repo. SQLite ignores the lock (F8)."""
    return (
        select(Repo)
        .where(Repo.id == repo_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


@router.delete("/repos/{repo_id}", status_code=204)
def delete_repo(repo: Repo = Depends(get_owned_repo), db: Session = Depends(get_db)) -> Response:
    # While the worker is writing a repo's rows, deleting it would pull them out from under it.
    # The status is checked on the locked row, so a claim can't slip in between check and delete.
    repo = db.scalars(locked_repo_query(repo.id)).first()
    if repo is None:  # deleted by a concurrent request since get_owned_repo read it
        db.rollback()
        return Response(status_code=204)
    if repo.status in BUSY:
        raise ApiError(
            409, "repo_busy", "This repo is still being processed. Try again in a moment."
        )
    repo_id = repo.id
    db.delete(repo)  # ON DELETE CASCADE removes files, graph, questions, sessions, answers ...
    db.commit()
    upload_path(repo_id, get_settings().UPLOAD_DIR).unlink(missing_ok=True)  # a queued zip
    return Response(status_code=204)


def _spec_too_large() -> ApiError:
    return ApiError(
        413, "spec_too_large", f"The assignment spec is over {MAX_SPEC_BYTES // 1024} KB."
    )


def spec_filename(filename: str | None) -> str:
    name = re.split(r"[\\/]", filename or "")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:MAX_NAME] or "spec.txt"


@router.post("/repos/{repo_id}/spec")
async def put_spec(
    file: UploadFile = File(),
    repo: Repo = Depends(get_owned_repo),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    data = await file.read(MAX_SPEC_BYTES + 1)
    if len(data) > MAX_SPEC_BYTES:
        raise _spec_too_large()
    text = decode_text(data)
    if text is None:
        raise ApiError(400, "not_text", "The assignment spec must be a UTF-8 text file.")
    if not text.strip():
        raise ApiError(400, "empty_spec", "The assignment spec is empty.")
    filename = spec_filename(file.filename)
    # The spec reaches the model like repo files do, so it is scrubbed the same way first.
    text = scrub_file(filename, text).content
    spec = db.scalar(select(AssignmentSpec).where(AssignmentSpec.repo_id == repo.id))
    if spec is None:
        spec = AssignmentSpec(repo_id=repo.id, filename="", content="")
        db.add(spec)
    spec.filename = filename
    spec.content = text
    db.commit()
    return {"repo_id": repo.id, "filename": spec.filename, "bytes": len(data)}


put_spec.max_body_bytes = MAX_SPEC_BYTES + MULTIPART_SLACK
put_spec.too_large = _spec_too_large


# --- B-6: features, graph, files -------------------------------------------------------------


def _not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"No such {what} in this repo.")


def node_label(sym: Symbol) -> str:
    parts = sym.qualname.split(".")
    return ".".join(parts[-2:]) if sym.kind == SymbolKind.method else parts[-1]


@router.get("/repos/{repo_id}/features")
def list_features(
    repo: Repo = Depends(get_owned_repo), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    counts = (
        select(FeatureSymbol.feature_id, func.count().label("n"))
        .group_by(FeatureSymbol.feature_id)
        .subquery()
    )
    rows = db.execute(
        select(Feature, Symbol, RepoFile.path, counts.c.n)
        .join(Symbol, Symbol.id == Feature.entry_symbol_id)
        .join(RepoFile, RepoFile.id == Symbol.file_id)
        .outerjoin(counts, counts.c.feature_id == Feature.id)
        .where(Feature.repo_id == repo.id)
        .order_by(Feature.id)
    ).all()
    texts = FileTexts(db, repo.id, (sym.file_id for _, sym, _, _ in rows))
    return [
        {
            "id": feature.id,
            "name": feature.name,
            "entry": {
                "symbol_id": sym.id,
                "qualname": sym.qualname,
                "entry_kind": sym.entry_kind.value if sym.entry_kind else None,
                "path": path,
                "line": sym.start_line,
                "label": entry_label(sym, texts),
            },
            "node_count": n or 0,
        }
        for feature, sym, path, n in rows
    ]


def _scored_answers(user_id: int, repo_id: int):
    """The user's scored answers on this repo's questions (F6: band NULL = not scored)."""
    return (
        select(Answer.id, Answer.band, Question.symbol_id, Question.feature_id)
        .join(Question, Question.id == Answer.question_id)
        .join(ReviewSession, ReviewSession.id == Answer.session_id)
        .where(
            ReviewSession.user_id == user_id,
            Question.repo_id == repo_id,
            Answer.band.is_not(None),
        )
    )


def node_bands(db: Session, user_id: int, repo_id: int, symbol_ids: list[int]) -> dict[int, str]:
    """F2: band of the latest scored answer per symbol (latest = highest answer id)."""
    bands = {sid: Band.not_yet.value for sid in symbol_ids}
    if not symbol_ids:
        return bands
    rows = db.execute(
        _scored_answers(user_id, repo_id)
        .where(Question.symbol_id.in_(symbol_ids))
        .order_by(Answer.id)
    ).all()
    for row in rows:  # ascending, so the latest answer wins
        bands[row.symbol_id] = row.band.value
    return bands


@router.get("/repos/{repo_id}/features/{feature_id}/graph")
def feature_graph(
    feature_id: int, repo: Repo = Depends(get_owned_repo), db: Session = Depends(get_db)
) -> dict[str, Any]:
    feature = db.scalar(select(Feature).where(Feature.id == feature_id, Feature.repo_id == repo.id))
    if feature is None:
        raise _not_found("feature")
    rows = db.execute(
        select(Symbol, RepoFile.path)
        .join(FeatureSymbol, FeatureSymbol.symbol_id == Symbol.id)
        .join(RepoFile, RepoFile.id == Symbol.file_id)
        .where(FeatureSymbol.feature_id == feature.id)
        .order_by(FeatureSymbol.depth, Symbol.qualname)
    ).all()
    ids = [sym.id for sym, _ in rows]
    bands = node_bands(db, repo.owner_id, repo.id, ids)
    entries = [sym for sym, _ in rows if sym.is_entry_point]
    texts = FileTexts(db, repo.id, (sym.file_id for sym in entries))
    nodes = [
        {
            "id": sym.id,
            "qualname": sym.qualname,
            "label": entry_label(sym, texts) if sym.is_entry_point else node_label(sym),
            "kind": sym.kind.value,
            "file_id": sym.file_id,
            "path": path,
            "start_line": sym.start_line,
            "end_line": sym.end_line,
            "is_entry_point": sym.is_entry_point,
            "band": bands[sym.id],
        }
        for sym, path in rows
    ]

    node_ids = set(ids)
    edges = []
    if ids:
        for edge in db.scalars(
            select(CallEdge)
            .where(CallEdge.repo_id == repo.id, CallEdge.caller_id.in_(ids))
            .order_by(CallEdge.caller_id, CallEdge.call_line, CallEdge.id)
        ):
            if edge.callee_id is not None and edge.callee_id not in node_ids:
                continue  # resolved into another feature's code: not part of this subgraph
            edges.append(
                {
                    "id": edge.id,
                    "source": edge.caller_id,
                    "target": edge.callee_id,
                    "callee_text": edge.callee_text,
                    "resolved": edge.resolved and edge.callee_id is not None,
                    "call_line": edge.call_line,
                }
            )

    attempted = db.execute(
        _scored_answers(repo.owner_id, repo.id).where(Question.feature_id == feature.id).limit(1)
    ).first()
    return {
        "feature": {
            "id": feature.id,
            "name": feature.name,
            "summary": feature.summary if attempted else None,  # F3
        },
        "nodes": nodes,
        "edges": edges,
    }


@router.get("/repos/{repo_id}/files/{file_id}")
def file_lines(
    file_id: int,
    start: int | None = None,
    end: int | None = None,
    repo: Repo = Depends(get_owned_repo),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    path = db.scalar(
        select(RepoFile.path).where(RepoFile.id == file_id, RepoFile.repo_id == repo.id)
    )
    if path is None:
        raise _not_found("file")
    if start is None or end is None:
        raise ApiError(400, "bad_range", "Give both start and end line numbers.")
    if end - start + 1 > MAX_FILE_LINES:
        raise ApiError(400, "range_too_long", f"Ask for at most {MAX_FILE_LINES} lines at a time.")
    try:
        lines = get_lines(db, repo.id, path, start, end)
    except CitationError as exc:
        status = 404 if exc.code == "file_not_found" else 400
        raise ApiError(status, exc.code, str(exc)) from exc
    return {"file_id": file_id, "path": path, "start": start, "end": end, "lines": lines}
