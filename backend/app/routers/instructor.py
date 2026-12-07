"""Instructor API (V-6; spec "API endpoints" and "Roles and access control").

    GET  /instructor/courses                    courses I teach: opted-in and open-flag counts
    GET  /instructor/courses/{cid}/readiness    anonymized band counts per question type
    GET  /instructor/courses/{cid}/flags        open disputed scores, anonymized
    POST /instructor/flags/{flag_id}            uphold or change the band, with a reason

Every route needs the ``instructor`` role (403 otherwise). Course-scoped routes also need an
``enrollments`` row with ``course_role = instructor`` in that course; without one, the course
(or flag) answers 404, as if it didn't exist.

Student data is read only through the views in ``app.instructor_views``, which have no user id,
username or display name. Readiness is ``null`` below ``MIN_OPTED_IN`` opted-in students, and
below ``MIN_OPTED_IN`` opted-in students with a scored answer (five opted in but one answering
would show that one student's bands), so no one can be singled out. Flags are shown for every student of the course (a dispute asks for a
review; opting in is about the class view), but without anything that names the student.

Deciding a flag writes ``answers.band`` (on a change), the flag's decision, one ``audit_log`` row
(action ``band_changed`` for both decisions; ``detail.decision`` is ``upheld`` or ``changed``)
in one transaction, then the student's recomputed ``mastery`` in its own
(``refresh_mastery``). The instructor's reason is
kept in that row for the record; ``GET /admin/audit`` leaves it out (admins don't read work).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app import instructor_views  # noqa: F401  (the views' create_all hook)
from app.audit import write_audit
from app.auth.deps import require_role
from app.auth.errors import AuthError, not_found
from app.db import get_db
from app.graph.citations import split_lines
from app.mastery import refresh_mastery
from app.models import (
    Answer,
    Band,
    Course,
    CourseRole,
    Enrollment,
    FlagStatus,
    QuestionType,
    Repo,
    RepoFile,
    ReviewSession,
    Role,
    ScoreFlag,
    User,
)

MIN_OPTED_IN = 5
MAX_REASON = 2000

router = APIRouter(prefix="/instructor", tags=["instructor"])
instructor = require_role(Role.instructor.value)


def _taught(db: Session, user: User, course_id: int) -> bool:
    return (
        db.scalar(
            select(Enrollment.course_id).where(
                Enrollment.course_id == course_id,
                Enrollment.user_id == user.id,
                Enrollment.course_role == CourseRole.instructor,
            )
        )
        is not None
    )


def _taught_course(db: Session, user: User, course_id: int) -> Course:
    course = db.get(Course, course_id)
    if course is None or not _taught(db, user, course_id):
        raise not_found()
    return course


def _opted_in(db: Session, course_id: int) -> int:
    count = db.execute(
        text("SELECT opted_in_count FROM v_course_opted_in WHERE course_id = :cid"),
        {"cid": course_id},
    ).scalar()
    return int(count or 0)


def _answering(db: Session, course_id: int) -> int:
    count = db.execute(
        text("SELECT answering_count FROM v_course_answering WHERE course_id = :cid"),
        {"cid": course_id},
    ).scalar()
    return int(count or 0)


@router.get("/courses")
def list_courses(
    user: User = Depends(instructor), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    courses = db.scalars(
        select(Course)
        .join(Enrollment, Enrollment.course_id == Course.id)
        .where(Enrollment.user_id == user.id, Enrollment.course_role == CourseRole.instructor)
        .order_by(Course.code, Course.term, Course.id)
    ).all()
    ids = [c.id for c in courses]
    students = dict(
        db.execute(
            select(Enrollment.course_id, func.count())
            .where(Enrollment.course_id.in_(ids), Enrollment.course_role == CourseRole.student)
            .group_by(Enrollment.course_id)
        ).all()
    )
    open_flags = dict(
        db.execute(
            text(
                "SELECT course_id, COUNT(*) FROM v_course_flags "
                "WHERE status = 'open' GROUP BY course_id"
            )
        ).all()
    )
    return [
        {
            "id": c.id,
            "code": c.code,
            "term": c.term,
            "name": c.name,
            "opted_in_count": _opted_in(db, c.id),
            "student_count": int(students.get(c.id, 0)),
            "open_flag_count": int(open_flags.get(c.id, 0)),
        }
        for c in courses
    ]


@router.get("/courses/{course_id}/readiness")
def course_readiness(
    course_id: int, user: User = Depends(instructor), db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Scored answers per question type and band, by opted-in students. ``question_types`` is
    ``null`` below ``MIN_OPTED_IN`` opted-in students, or below that many of them with a scored
    answer. ``not_yet`` is always 0 here: an answer is scored
    ``strong``/``partial``/``weak`` or not at all; the key is kept so every band is present."""
    _taught_course(db, user, course_id)
    opted_in = _opted_in(db, course_id)
    if opted_in < MIN_OPTED_IN or _answering(db, course_id) < MIN_OPTED_IN:
        return {"opted_in_count": opted_in, "question_types": None}
    counts = {qt.value: {b.value: 0 for b in Band} for qt in QuestionType}
    for qtype, band, n in db.execute(
        text(
            "SELECT question_type, band, answer_count FROM v_course_answer_bands "
            "WHERE course_id = :cid"
        ),
        {"cid": course_id},
    ):
        if qtype in counts and band in counts[qtype]:
            counts[qtype][band] += int(n)
    return {
        "opted_in_count": opted_in,
        "question_types": [{"type": qt, "band_counts": bc} for qt, bc in counts.items()],
    }


def _cite(db: Session, file_id: int, start: int, end: int) -> tuple[dict[str, Any], list[str]]:
    file = db.get(RepoFile, file_id)
    if file is None:
        return {"file_id": file_id, "path": None, "start": start, "end": end}, []
    lines = split_lines(file.content)[max(start, 1) - 1 : end]
    return {"file_id": file_id, "path": file.path, "start": start, "end": end}, lines


@router.get("/courses/{course_id}/flags")
def course_flags(
    course_id: int, user: User = Depends(instructor), db: Session = Depends(get_db)
) -> list[dict[str, Any]]:
    _taught_course(db, user, course_id)
    rows = db.execute(
        text(
            "SELECT flag_id, status, reason, question_type, question_text, cite_file_id, "
            "cite_start, cite_end, answer_text, band, evidence_quote, evidence_cite "
            "FROM v_course_flags WHERE course_id = :cid AND status = 'open' ORDER BY flag_id"
        ),
        {"cid": course_id},
    ).mappings()
    out = []
    for row in rows:
        cite, lines = _cite(db, row["cite_file_id"], row["cite_start"], row["cite_end"])
        evidence = row["evidence_cite"]
        if isinstance(evidence, str):  # JSON is TEXT on SQLite and read raw through a view
            evidence = json.loads(evidence)
        out.append(
            {
                "id": row["flag_id"],
                "status": row["status"],
                "reason": row["reason"],
                # score_flags has no timestamp column (spec data model), so none is sent.
                "flagged_at": None,
                "question": {
                    "type": row["question_type"],
                    "text": row["question_text"],
                    "cite": cite,
                },  # fmt: skip
                "cited_lines": lines,
                "answer": {
                    "text": row["answer_text"],
                    "band": row["band"],
                    "evidence_quote": row["evidence_quote"],
                    "evidence_cite": evidence,
                },
            }
        )
    return out


class FlagDecision(BaseModel):
    action: Literal["uphold", "change"]
    reason: str = Field(min_length=1, max_length=MAX_REASON)
    new_band: Literal["strong", "partial", "weak"] | None = None

    @model_validator(mode="after")
    def _band_matches_action(self) -> FlagDecision:
        if not self.reason.strip():
            raise ValueError("give a reason")
        if self.action == "change" and self.new_band is None:
            raise ValueError("a change needs new_band")
        if self.action == "uphold" and self.new_band is not None:
            raise ValueError("an uphold keeps the band; leave new_band out")
        return self


@dataclass
class _OpenFlag:
    flag: ScoreFlag
    answer: Answer
    session: ReviewSession


def _flag_in_my_course(
    flag_id: int, user: User = Depends(instructor), db: Session = Depends(get_db)
) -> _OpenFlag:
    """The open flag, if it is in a course the caller teaches. A dependency, so the 404 (and
    409) come before the body is validated: a bad body never tells apart flags that exist."""
    # Lock the flag row (MySQL) so two instructors can't decide it twice.
    flag = db.scalar(select(ScoreFlag).where(ScoreFlag.id == flag_id).with_for_update())
    answer = db.get(Answer, flag.answer_id) if flag is not None else None
    session = db.get(ReviewSession, answer.session_id) if answer is not None else None
    repo = db.get(Repo, session.repo_id) if session is not None else None
    if repo is None or not _taught(db, user, repo.course_id):
        raise not_found()
    if flag.status != FlagStatus.open:
        raise AuthError(409, "flag_resolved", "This dispute was already decided.")
    return _OpenFlag(flag=flag, answer=answer, session=session)


@router.post("/flags/{flag_id}")
def decide_flag(
    body: FlagDecision,
    target: _OpenFlag = Depends(_flag_in_my_course),
    user: User = Depends(instructor),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    flag, answer, session = target.flag, target.answer, target.session
    from_band = answer.band
    now = datetime.now(UTC).replace(tzinfo=None)
    flag.reviewer_id = user.id
    flag.resolved_at = now
    detail: dict[str, Any] = {
        "decision": "upheld" if body.action == "uphold" else "changed",
        "from_band": from_band.value if from_band is not None else None,
        "reason": body.reason.strip(),
    }
    if body.action == "change":
        to_band = Band(body.new_band)
        answer.band = to_band
        flag.status = FlagStatus.changed
        flag.new_band = to_band
        detail["to_band"] = to_band.value
        write_audit(db, user.id, "band_changed", "flag", flag.id, detail)
    else:
        flag.status = FlagStatus.upheld
        write_audit(db, user.id, "band_changed", "flag", flag.id, detail)
    db.commit()
    # The student's mastery cache, after the decision is saved (see app.mastery).
    refresh_mastery(db, session.user_id, session.repo_id)
    return {
        "flag_id": flag.id,
        "status": flag.status.value,
        "band": answer.band.value if answer.band is not None else None,
    }
