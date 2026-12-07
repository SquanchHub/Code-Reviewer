"""Seed the synthetic demo accounts (V-3, workplan §4.6).

    docker compose run --rm backend python -m app.seed

Creates ``admin1``, ``prof1`` (instructor, CS639), ``prof2`` (instructor, CS540),
``student1``-``student7`` (CS639; 1-6 share with their instructor, 7 doesn't) and ``student8``
(CS540), all with the password in ``SEED_PASSWORD``. That password is set only in the VM's
``/opt/viva/.env`` and each person's local ``.env``; it is never committed.

Idempotent: it only adds what is missing and never changes a row that already exists, so it is
safe to re-run, and an admin's later changes (a deactivation, a sharing choice, a new password)
survive it. Every account here is synthetic.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.passwords import MAX_PASSWORD_BYTES, hash_password
from app.config import get_settings
from app.models import Course, CourseRole, Enrollment, Role, User

TERM = "Fall 2026"
MIN_PASSWORD_LEN = 12  # every demo account shares this password, so it can't be a weak one


@dataclass(frozen=True)
class SeedCourse:
    code: str
    name: str


@dataclass(frozen=True)
class SeedUser:
    username: str
    role: Role
    display_name: str
    course: str | None = None  # course code; the course role follows the user's role
    share_with_instructor: bool = False


COURSES = (
    SeedCourse("CS639", "AI-Assisted Software Development"),
    SeedCourse("CS540", "Introduction to Artificial Intelligence"),
)

USERS = (
    SeedUser("admin1", Role.admin, "Admin One"),
    SeedUser("prof1", Role.instructor, "Prof One", course="CS639"),
    SeedUser("prof2", Role.instructor, "Prof Two", course="CS540"),
    *(
        SeedUser(f"student{n}", Role.student, f"Student {n}", "CS639", share_with_instructor=n <= 6)
        for n in range(1, 8)
    ),
    SeedUser("student8", Role.student, "Student 8", course="CS540"),
)


class SeedError(ValueError):
    """The seed refused to run (no usable SEED_PASSWORD)."""


@dataclass
class SeedResult:
    courses: int = 0
    users: int = 0
    enrollments: int = 0

    def __str__(self) -> str:
        return f"created {self.users} users, {self.courses} courses, {self.enrollments} enrollments"


def check_password(password: str) -> None:
    if not password:
        raise SeedError("SEED_PASSWORD is not set. Put it in .env (never commit it).")
    if len(password) < MIN_PASSWORD_LEN:
        raise SeedError(f"SEED_PASSWORD must be at least {MIN_PASSWORD_LEN} characters.")
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise SeedError(f"SEED_PASSWORD must be at most {MAX_PASSWORD_BYTES} bytes.")


def seed(db: Session, password: str) -> SeedResult:
    """Add the missing §4.6 courses, users and enrollments, then commit."""
    check_password(password)
    result = SeedResult()

    admin = _ensure_user(db, USERS[0], password, result)
    courses: dict[str, Course] = {}
    for spec in COURSES:
        course = db.scalar(select(Course).where(Course.code == spec.code, Course.term == TERM))
        if course is None:
            course = Course(code=spec.code, term=TERM, name=spec.name, created_by=admin.id)
            db.add(course)
            db.flush()
            result.courses += 1
        courses[spec.code] = course

    for spec in USERS[1:]:
        user = _ensure_user(db, spec, password, result)
        if spec.course is None:
            continue
        course = courses[spec.course]
        if db.get(Enrollment, (course.id, user.id)) is None:
            role = CourseRole.instructor if spec.role == Role.instructor else CourseRole.student
            db.add(Enrollment(course_id=course.id, user_id=user.id, course_role=role))
            result.enrollments += 1

    db.commit()
    return result


def _ensure_user(db: Session, spec: SeedUser, password: str, result: SeedResult) -> User:
    user = db.scalar(select(User).where(User.username == spec.username))
    if user is None:
        user = User(
            username=spec.username,
            password_hash=hash_password(password),
            role=spec.role,
            display_name=spec.display_name,
            share_with_instructor=spec.share_with_instructor,
            active=True,
        )
        db.add(user)
        db.flush()
        result.users += 1
    return user


def main() -> int:
    from app.db import SessionLocal

    try:
        check_password(get_settings().SEED_PASSWORD)
    except SeedError as exc:
        print(f"seed: {exc}", file=sys.stderr)
        return 1
    with SessionLocal() as db:
        result = seed(db, get_settings().SEED_PASSWORD)
    print(f"seed: {result} (existing rows left unchanged)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
