"""Admin API (V-7; spec "API endpoints" and "Roles and access control").

    GET    /admin/users                          accounts with role, active state and courses
    POST   /admin/users                          create a synthetic account, temporary password
    PATCH  /admin/users/{uid}                    change role and/or active state
    DELETE /admin/users/{uid}                    delete the account and all its work
    GET    /admin/courses                        courses with enrollment counts
    POST   /admin/courses                        create a course
    POST   /admin/courses/{cid}/enrollments      add a user as student or instructor
    DELETE /admin/courses/{cid}/enrollments/{uid}
    GET    /admin/audit                          the audit log, filtered by actor, action, date
    GET    /admin/status                         queue depth, failed uploads, model failures (24 h)

Every route needs the ``admin`` role (403 otherwise). Admins run the service; nothing here
returns a repo, code, answer or score. Every change writes one ``audit_log`` row in the same
transaction (``write_audit``); its ``detail`` holds usernames, roles and course codes only, never
a password.

The last active admin can't be demoted, deactivated or deleted (409 ``last_admin``): the active
admins are counted on locked rows, so two requests can't each remove "the other" admin.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import write_audit
from app.auth import passwords
from app.auth.deps import require_role
from app.auth.errors import AuthError, not_found
from app.config import get_settings
from app.db import get_db
from app.ingest.storage import upload_path
from app.models import (
    AuditLog,
    Course,
    CourseRole,
    Enrollment,
    Repo,
    RepoStatus,
    Role,
    User,
)

USERNAME_PATTERN = r"^[a-z][a-z0-9_.-]{2,31}$"
AUDIT_LIMIT = 500
# Audit actions written by the system (workplan F1): their NULL actor means "system". Any other
# row with a NULL actor was written by a user who has since been deleted.
SYSTEM_ACTIONS = {"model_error", "model_timeout"}
# Free text in a row's detail that an admin must not read (an instructor's reason can quote a
# student's answer).
HIDDEN_DETAIL = {"reason"}
MIN_TEMP_PASSWORD = 8
BUSY = (RepoStatus.scrubbing, RepoStatus.parsing)

router = APIRouter(prefix="/admin", tags=["admin"])
admin = require_role(Role.admin.value)


def _conflict(code: str, detail: str) -> AuthError:
    return AuthError(409, code, detail)


def _commit_or_conflict(db: Session, code: str, detail: str) -> None:
    """Commit; a unique-key race with a concurrent identical request becomes a 409, not a 500."""
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise _conflict(code, detail) from None


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # stored naive UTC, like CURRENT_TIMESTAMP


# --------------------------------------------------------------------------- users


def _user_json(user: User, courses: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role.value,
        "active": user.active,
        "course_count": len(courses),
        "courses": courses,
    }


def _courses_of(db: Session, user_ids: list[int]) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {uid: [] for uid in user_ids}
    if not user_ids:
        return out
    for uid, course, role in db.execute(
        select(Enrollment.user_id, Course, Enrollment.course_role)
        .join(Course, Course.id == Enrollment.course_id)
        .where(Enrollment.user_id.in_(user_ids))
        .order_by(Course.code, Course.term, Course.id)
    ):
        out[uid].append(
            {"id": course.id, "code": course.code, "term": course.term, "course_role": role.value}
        )
    return out


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise not_found()
    return user


def _ensure_other_active_admin(db: Session, user: User) -> None:
    """409 if ``user`` is the only active admin. Locks the active admin rows (MySQL)."""
    if user.role != Role.admin or not user.active:
        return
    admins = db.scalars(
        select(User.id).where(User.role == Role.admin, User.active.is_(True)).with_for_update()
    ).all()
    if [uid for uid in admins if uid != user.id] == []:
        raise _conflict("last_admin", "This is the last active admin; add another admin first.")


@router.get("/users")
def list_users(_: User = Depends(admin), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    users = db.scalars(select(User).order_by(User.username)).all()
    courses = _courses_of(db, [u.id for u in users])
    return [_user_json(u, courses[u.id]) for u in users]


class UserCreate(BaseModel):
    username: str = Field(pattern=USERNAME_PATTERN)
    display_name: str = Field(min_length=1, max_length=80)
    role: Role
    temporary_password: str = Field(min_length=MIN_TEMP_PASSWORD, repr=False)

    @model_validator(mode="after")
    def _fits_bcrypt(self) -> UserCreate:
        if len(self.temporary_password.encode("utf-8")) > passwords.MAX_PASSWORD_BYTES:
            raise ValueError(f"the password must be at most {passwords.MAX_PASSWORD_BYTES} bytes")
        return self


@router.post("/users", status_code=201)
def create_user(
    body: UserCreate, actor: User = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    if db.scalar(select(User.id).where(User.username == body.username)) is not None:
        raise _conflict("username_taken", "That username is taken.")
    display_name = body.display_name.strip()
    if not display_name:
        raise AuthError(422, "validation_error", "Enter a display name.")
    user = User(
        username=body.username,
        display_name=display_name,
        role=body.role,
        password_hash=passwords.hash_password(body.temporary_password),
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _conflict("username_taken", "That username is taken.") from None
    write_audit(
        db, actor.id, "user_created", "user", user.id,
        {"username": user.username, "role": user.role.value},
    )  # fmt: skip
    _commit_or_conflict(db, "username_taken", "That username is taken.")
    return _user_json(user, [])


class UserUpdate(BaseModel):
    role: Role | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def _something(self) -> UserUpdate:
        if self.role is None and self.active is None:
            raise ValueError("send role or active")
        return self


@router.patch("/users/{user_id}")
def update_user(
    user_id: int, body: UserUpdate, actor: User = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    user = _get_user(db, user_id)
    demote = body.role is not None and body.role != user.role and user.role == Role.admin
    deactivate = body.active is False and user.active
    if demote or deactivate:
        _ensure_other_active_admin(db, user)
    if body.role is not None and body.role != user.role:
        # Enrollments must match the account's role (see ``enroll``); unenroll first.
        enrolled = db.scalar(select(func.count()).where(Enrollment.user_id == user.id))
        if enrolled:
            raise _conflict(
                "enrolled", "Remove this user from their courses before changing the role."
            )

    if body.role is not None and body.role != user.role:
        from_role = user.role
        user.role = body.role
        write_audit(
            db, actor.id, "role_changed", "user", user.id,
            {"username": user.username, "from_role": from_role.value, "to_role": body.role.value},
        )  # fmt: skip
    if body.active is not None and body.active != user.active:
        user.active = body.active
        action = "user_reactivated" if body.active else "user_deactivated"
        write_audit(
            db, actor.id, action, "user", user.id,
            {"username": user.username, "active": body.active},
        )  # fmt: skip
    db.commit()
    return _user_json(user, _courses_of(db, [user.id])[user.id])


@router.delete("/users/{user_id}", status_code=204)
def delete_user(
    user_id: int, actor: User = Depends(admin), db: Session = Depends(get_db)
) -> Response:
    user = _get_user(db, user_id)
    _ensure_other_active_admin(db, user)
    repos = db.execute(
        select(Repo.id, Repo.status).where(Repo.owner_id == user.id).with_for_update()
    ).all()
    if any(status in BUSY for _, status in repos):
        raise _conflict("user_busy", "A repo of this user is being processed. Try again soon.")
    write_audit(
        db, actor.id, "user_deleted", "user", user.id,
        {"username": user.username, "role": user.role.value},
    )  # fmt: skip
    db.delete(user)  # ON DELETE CASCADE: repos, sessions, answers, flags, mastery, enrollments
    db.commit()
    upload_dir = get_settings().UPLOAD_DIR
    for repo_id, _ in repos:
        upload_path(repo_id, upload_dir).unlink(missing_ok=True)  # a queued zip
    return Response(status_code=204)


# --------------------------------------------------------------------------- courses


def _get_course(db: Session, course_id: int) -> Course:
    course = db.get(Course, course_id)
    if course is None:
        raise not_found()
    return course


def _course_json(db: Session, course: Course) -> dict[str, Any]:
    counts = dict(
        db.execute(
            select(Enrollment.course_role, func.count())
            .where(Enrollment.course_id == course.id)
            .group_by(Enrollment.course_role)
        ).all()
    )
    return {
        "id": course.id,
        "code": course.code,
        "term": course.term,
        "name": course.name,
        "student_count": int(counts.get(CourseRole.student, 0)),
        "instructor_count": int(counts.get(CourseRole.instructor, 0)),
    }


@router.get("/courses")
def list_courses(_: User = Depends(admin), db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    courses = db.scalars(select(Course).order_by(Course.code, Course.term, Course.id)).all()
    return [_course_json(db, c) for c in courses]


class CourseCreate(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9-]{1,16}$")
    term: str = Field(pattern=r"^[A-Za-z0-9 ]{1,32}$")
    name: str = Field(min_length=1, max_length=120)


@router.post("/courses", status_code=201)
def create_course(
    body: CourseCreate, actor: User = Depends(admin), db: Session = Depends(get_db)
) -> dict[str, Any]:
    term, name = body.term.strip(), body.name.strip()
    if not term or not name:
        raise AuthError(422, "validation_error", "Enter a term and a name.")
    exists = db.scalar(select(Course.id).where(Course.code == body.code, Course.term == term))
    if exists is not None:
        raise _conflict("course_exists", "That course already exists for this term.")
    course = Course(code=body.code, term=term, name=name, created_by=actor.id)
    db.add(course)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _conflict("course_exists", "That course already exists for this term.") from None
    write_audit(
        db, actor.id, "course_created", "course", course.id,
        {"course_code": course.code, "course_term": course.term},
    )  # fmt: skip
    db.commit()
    return _course_json(db, course)


class EnrollmentCreate(BaseModel):
    user_id: int
    course_role: CourseRole


@router.post("/courses/{course_id}/enrollments", status_code=201)
def enroll(
    course_id: int,
    body: EnrollmentCreate,
    actor: User = Depends(admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    course = _get_course(db, course_id)
    user = _get_user(db, body.user_id)
    # A student account is enrolled as a student, an instructor account as an instructor;
    # admins are never enrolled (they don't read course work).
    if user.role.value != body.course_role.value:
        raise AuthError(
            422, "role_mismatch", f"A {user.role.value} account can't be enrolled as that role."
        )
    existing = db.get(Enrollment, (course.id, user.id))
    if existing is not None:
        raise _conflict("already_enrolled", "This user is already in the course.")
    db.add(Enrollment(course_id=course.id, user_id=user.id, course_role=body.course_role))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise _conflict("already_enrolled", "This user is already in the course.") from None
    write_audit(
        db, actor.id, "enrollment_added", "enrollment", course.id,
        {"username": user.username, "course_code": course.code, "course_term": course.term,
         "course_role": body.course_role.value},
    )  # fmt: skip
    db.commit()
    return {"course_id": course.id, "user_id": user.id, "course_role": body.course_role.value}


@router.delete("/courses/{course_id}/enrollments/{user_id}", status_code=204)
def unenroll(
    course_id: int, user_id: int, actor: User = Depends(admin), db: Session = Depends(get_db)
) -> Response:
    course = _get_course(db, course_id)
    user = _get_user(db, user_id)
    enrollment = db.get(Enrollment, (course.id, user.id))
    if enrollment is None:
        raise AuthError(404, "not_enrolled", "This user is not in the course.")
    role = enrollment.course_role
    db.delete(enrollment)
    write_audit(
        db, actor.id, "enrollment_removed", "enrollment", course.id,
        {"username": user.username, "course_code": course.code, "course_term": course.term,
         "course_role": role.value},
    )  # fmt: skip
    db.commit()
    return Response(status_code=204)


# --------------------------------------------------------------------------- audit & status


@router.get("/audit")
def read_audit(
    actor_id: int | None = None,
    action: str | None = Query(None, max_length=64),
    since: date | None = None,
    until: date | None = None,
    _: User = Depends(admin),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Newest first, at most ``AUDIT_LIMIT`` rows. ``since``/``until`` are inclusive UTC dates."""
    query = select(AuditLog, User.username).outerjoin(User, User.id == AuditLog.actor_id)
    if actor_id is not None:
        query = query.where(AuditLog.actor_id == actor_id)
    if action:
        query = query.where(AuditLog.action == action)
    if since is not None:
        query = query.where(AuditLog.at >= datetime.combine(since, datetime.min.time()))
    if until is not None:
        end = datetime.combine(until + timedelta(days=1), datetime.min.time())
        query = query.where(AuditLog.at < end)
    rows = db.execute(query.order_by(AuditLog.at.desc(), AuditLog.id.desc()).limit(AUDIT_LIMIT))
    return [
        {
            "id": row.id,
            "at": row.at.isoformat(),
            "actor": (
                {"id": row.actor_id, "username": username}
                if username
                else None
                if row.action in SYSTEM_ACTIONS
                else {"id": None, "username": None}  # a deleted user, not the system
            ),
            "action": row.action,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "detail": {k: v for k, v in (row.detail_json or {}).items() if k not in HIDDEN_DETAIL},
        }
        for row, username in rows
    ]


@router.get("/status")
def status(_: User = Depends(admin), db: Session = Depends(get_db)) -> dict[str, int]:
    """Repos waiting for the worker, repos uploaded in the last 24 h that failed, and model
    errors and timeouts in the last 24 h (``audit_log`` system rows, workplan F1)."""
    since = _now() - timedelta(hours=24)

    def model_rows(action: str) -> int:
        return db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == action, AuditLog.at >= since)
        ) or 0  # fmt: skip

    return {
        "queue_depth": db.scalar(
            select(func.count()).select_from(Repo).where(Repo.status == RepoStatus.queued)
        )
        or 0,  # fmt: skip
        "failed_uploads_24h": db.scalar(
            select(func.count())
            .select_from(Repo)
            .where(Repo.status == RepoStatus.failed, Repo.uploaded_at >= since)
        )
        or 0,  # fmt: skip
        "model_errors_24h": model_rows("model_error"),
        "model_timeouts_24h": model_rows("model_timeout"),
    }
