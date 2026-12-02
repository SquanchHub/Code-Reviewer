"""
Single-use citation tickets and browser-bound view sessions
(docs/design-rag.md §9.4).

    POST …/rag/citations/{citation_id}/ticket   (Bearer, any course member)
        → {view_url: "/api/courses/{cid}/rag/view?ticket={t}#…"}
    GET  …/rag/view?ticket={t}                  (no Bearer: the ticket is the credential)

Tickets are minted from a citation row, never from a free-form path, so a click
always opens the exact snapshot and location that was cited, and students can
open only what a visible AI answer cited. A ticket lives FILE_TICKET_TTL_S in
Redis. Its first use deletes it (GETDEL) and opens a view session for
FILE_VIEW_SESSION_S: the same URL keeps working, but only with the cookie set
on that first response. Redis stores only hashes of the ticket (as the session
key) and of the cookie value. Course membership is re-checked on every
request. Every failure is the same 404.

Nothing here logs a ticket or a cookie value.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...common.exceptions import NotFoundError, QnaError
from ...config import settings
from ...models.course import Course, UserCourseAccess
from ...models.qa import Post, Question
from ...models.rag import AiAnswerCitation, RagFile, RagResource, RagSnapshot
from ...models.user import User
from .citations import citation_view, fragment_directive, resource_type_for

_TICKET = re.compile(r"^[A-Za-z0-9_-]{43}$")  # secrets.token_urlsafe(32)


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _not_found() -> NotFoundError:
    return NotFoundError("Not found")


def cookie_name(ticket: str) -> str:
    """One cookie per ticket, so several open files don't collide."""
    return f"qna_fv_{_sha256(ticket)[:16]}"


def view_path(course_id: int) -> str:
    return f"/api/courses/{course_id}/rag/view"


# --- minting -----------------------------------------------------------------


async def mint_citation_ticket(
    db: AsyncSession,
    redis: Redis,
    *,
    course_id: int,
    citation_id: int,
    user_id: str,
    viewer_is_staff: bool,
) -> str:
    """The view URL (path, query and anchor) for one cited app-served file."""
    row = (
        await db.execute(
            select(AiAnswerCitation, Post, Question)
            .join(Post, Post.id == AiAnswerCitation.post_id)
            .join(Question, Question.id == Post.question_id)
            .where(AiAnswerCitation.id == citation_id)
        )
    ).one_or_none()
    if row is None:
        raise _not_found()
    citation, post, question = row
    if (
        question.course_id != course_id
        or post.author_role != "AI"
        or citation.target_kind != "app_file"
        or (post.is_hidden and not viewer_is_staff)  # §6.10
        or citation.snapshot_id is None
        or citation.resource_id is None
        or not citation.file_path
    ):
        raise _not_found()
    # The cited snapshot must belong to the cited resource, in this course.
    snapshot = await db.get(RagSnapshot, citation.snapshot_id)
    resource = await db.get(RagResource, citation.resource_id)
    if (
        snapshot is None
        or resource is None
        or snapshot.resource_id != resource.id
        or resource.course_id != course_id
    ):
        raise _not_found()

    view = citation_view(citation.resource_type)
    payload: dict[str, Any] = {
        "user_id": user_id,
        "course_id": course_id,
        "resource_id": resource.id,
        "snapshot_id": snapshot.id,
        "path": citation.file_path,
        "view": view,
    }
    anchor = ""
    if view == "lines" and citation.line_start is not None:
        line_end = citation.line_end or citation.line_start
        payload["lines"] = [citation.line_start, line_end]
        anchor = f"#L{citation.line_start}"
    elif view == "pdf" and citation.page is not None:
        payload["page"] = citation.page
        anchor = f"#page={citation.page}"
    elif view == "text" and citation.frag_start:
        anchor = "#" + fragment_directive(citation.frag_start, citation.frag_end)

    ticket = await _store(redis, payload)
    return f"{view_path(course_id)}?ticket={ticket}{anchor}"


async def _store(redis: Redis, payload: dict[str, Any]) -> str:
    ticket = secrets.token_urlsafe(32)
    await redis.set(
        f"file_ticket:{ticket}", json.dumps(payload), ex=settings.FILE_TICKET_TTL_S
    )
    return ticket


# Views a staff member may open per file kind (§9.4); `original` is staff-only.
_STAFF_VIEWS = {
    "syllabus": {"text", "original"},
    "schedule": {"text", "original"},
    "repo_markdown": {"lines"},
    "repo_pdf": {"pdf"},
}


async def mint_file_ticket(
    db: AsyncSession,
    redis: Redis,
    *,
    course_id: int,
    resource_id: int,
    snapshot_id: int,
    path: str,
    view: str,
    user_id: str,
) -> str:
    """Staff route (Resources page): any snapshot of a course resource, by
    explicit snapshot id. 404 unless the resource is in the course, the
    snapshot is that resource's and the path is a file in it; 422 when the
    view doesn't suit the file. The ticket is marked staff-only, so every
    redemption re-checks the staff role."""
    resource = await db.get(RagResource, resource_id)
    snapshot = await db.get(RagSnapshot, snapshot_id)
    if (
        resource is None
        or resource.course_id != course_id
        or snapshot is None
        or snapshot.resource_id != resource.id
    ):
        raise _not_found()
    found = await db.execute(
        select(RagFile.id).where(
            RagFile.snapshot_id == snapshot.id, RagFile.path == path
        )
    )
    if found.first() is None:
        raise _not_found()
    try:
        kind = resource_type_for(resource.type, path)
    except ValueError:
        kind = None
    if view not in _STAFF_VIEWS.get(kind, set()):
        raise QnaError(
            "VIEW_NOT_AVAILABLE", "This view isn't available for this file", 422
        )
    ticket = await _store(redis, {
        "user_id": user_id,
        "course_id": course_id,
        "resource_id": resource.id,
        "snapshot_id": snapshot.id,
        "path": path,
        "view": view,
        "staff_only": True,
    })  # fmt: skip
    return f"{view_path(course_id)}?ticket={ticket}"


# --- redemption ----------------------------------------------------------------


@dataclass(frozen=True)
class ViewGrant:
    payload: dict[str, Any]
    # (name, value) to set on this response: only on the ticket's first use.
    new_cookie: tuple[str, str] | None


async def redeem(
    redis: Redis, *, course_id: int, ticket: str, cookies: dict[str, str]
) -> ViewGrant:
    """First use: consume the ticket and open a view session. Later: the same
    URL, only with that session's cookie. Raises the generic 404 otherwise."""
    if not _TICKET.match(ticket or ""):
        raise _not_found()
    session_key = f"file_view:{_sha256(ticket)}"
    name = cookie_name(ticket)

    raw = await redis.getdel(f"file_ticket:{ticket}")
    if raw is not None:
        payload = json.loads(raw)
        if payload.get("course_id") != course_id:
            raise _not_found()
        value = secrets.token_urlsafe(32)
        session = {**payload, "cookie_sha256": _sha256(value)}
        await redis.set(
            session_key, json.dumps(session), ex=settings.FILE_VIEW_SESSION_S
        )
        return ViewGrant(payload, (name, value))

    raw = await redis.get(session_key)
    presented = cookies.get(name)
    if raw is None or not presented:
        raise _not_found()
    session = json.loads(raw)
    if session.get("course_id") != course_id or not hmac.compare_digest(
        session.get("cookie_sha256", ""), _sha256(presented)
    ):
        raise _not_found()
    session.pop("cookie_sha256", None)
    return ViewGrant(session, None)


async def still_member(
    db: AsyncSession, user_id: str, course_id: int, *, require_staff: bool = False
) -> bool:
    """Re-checked on every view request: the user still exists, the course
    still exists, and the user is still a member (admins included, §9.4).
    Staff-route tickets also require the natural course role STAFF."""
    user = await db.get(User, user_id)
    if user is None or await db.get(Course, course_id) is None:
        return False
    if user.role == "ADMIN":
        return True
    access = await db.execute(
        select(UserCourseAccess.role).where(
            UserCourseAccess.user_id == user_id, UserCourseAccess.course_id == course_id
        )
    )
    role = access.scalar_one_or_none()
    return role is not None and (not require_staff or role == "STAFF")
