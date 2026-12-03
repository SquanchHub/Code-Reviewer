"""The 16 must-have tables from docs/spec.md, Data model.

Not here on purpose: `xapi_statements` (should-have) and `trace_runs` (stretch).

Portability (workplan F8): enums are VARCHAR + CHECK (`native_enum=False`), JSON is SQLAlchemy's
JSON type (TEXT on SQLite, JSON on MySQL 8), long text is TEXT on SQLite and LONGTEXT on MySQL.

Deletes cascade in the database (`ON DELETE CASCADE`), not the ORM:
  repo -> repo_files, assignment_specs, symbols, call_edges, features, feature_symbols,
          questions, review_sessions, answers, score_flags, mastery (through features)
  user -> repos (and everything above), enrollments, review_sessions, mastery
Rows that only *mention* a user (audit_log.actor_id, courses.created_by,
score_flags.reviewer_id) are set to NULL instead, so the audit trail survives.
Pointers that are not ownership are also SET NULL: answers.parent_answer_id (answers already
cascade through their session, and a CASCADE chain of follow-ups could pass MySQL's 15-level
cascade limit) and the review_sessions focus/resume pointers.

MySQL's default collation is case- and accent-insensitive, so file paths and symbol names use
utf8mb4_bin there (`a.py` and `A.py` are different files).
"""

import enum
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

# TEXT is 64 KB on MySQL; source files and specs can be larger.
LongText = Text().with_variant(mysql.LONGTEXT(), "mysql")


def BinaryString(length: int) -> String:
    """VARCHAR compared byte for byte on MySQL (case- and accent-sensitive); plain on SQLite."""
    return String(length).with_variant(mysql.VARCHAR(length, collation="utf8mb4_bin"), "mysql")


CASCADE = "CASCADE"
SET_NULL = "SET NULL"


class Role(enum.StrEnum):
    student = "student"
    instructor = "instructor"
    admin = "admin"


class CourseRole(enum.StrEnum):
    student = "student"
    instructor = "instructor"


class RepoStatus(enum.StrEnum):
    queued = "queued"
    scrubbing = "scrubbing"
    parsing = "parsing"
    ready = "ready"
    failed = "failed"


class SymbolKind(enum.StrEnum):
    function = "function"
    method = "method"
    # F4: an `if __name__ == "__main__":` block is stored as kind=function, entry_kind=main.
    klass = "class"


class EntryKind(enum.StrEnum):
    route = "route"
    main = "main"
    cli = "cli"


class QuestionType(enum.StrEnum):
    why = "why"
    what_if = "what_if"
    tradeoff = "tradeoff"
    change = "change"
    trace = "trace"


class SessionStatus(enum.StrEnum):
    # The spec lists `status` without values; §4.4 shows "ended".
    active = "active"
    ended = "ended"


class Band(enum.StrEnum):
    strong = "strong"
    partial = "partial"
    weak = "weak"
    not_yet = "not_yet"


class FlagStatus(enum.StrEnum):
    open = "open"
    upheld = "upheld"
    changed = "changed"


def enum_col(py_enum: type[enum.Enum], name: str) -> Enum:
    """Portable enum: VARCHAR + named CHECK constraint, storing the enum *values*."""
    return Enum(
        py_enum,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=16,
        values_callable=lambda e: [m.value for m in e],
        validate_strings=True,
    )


def fk(target: str, ondelete: str) -> ForeignKey:
    return ForeignKey(target, ondelete=ondelete)


# CURRENT_TIMESTAMP (no parentheses) is valid on SQLite and every MySQL 8 release.
NOW = text("CURRENT_TIMESTAMP")
FALSE = text("0")
TRUE = text("1")


def now_default() -> Any:
    return mapped_column(DateTime, nullable=False, server_default=NOW)


# --------------------------------------------------------------------------- people & courses


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[Role] = mapped_column(enum_col(Role, "role"), nullable=False)
    display_name: Mapped[str] = mapped_column(String(128), nullable=False)
    share_with_instructor: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=FALSE
    )
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=TRUE)
    created_at: Mapped[datetime] = now_default()


class Course(Base):
    __tablename__ = "courses"
    __table_args__ = (UniqueConstraint("code", "term"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    term: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    created_by: Mapped[int | None] = mapped_column(fk("users.id", SET_NULL), nullable=True)


class Enrollment(Base):
    __tablename__ = "enrollments"

    course_id: Mapped[int] = mapped_column(fk("courses.id", CASCADE), primary_key=True)
    user_id: Mapped[int] = mapped_column(fk("users.id", CASCADE), primary_key=True, index=True)
    course_role: Mapped[CourseRole] = mapped_column(
        enum_col(CourseRole, "course_role"), nullable=False
    )


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL = system (workplan F1: model_error / model_timeout rows) or a deleted user.
    actor_id: Mapped[int | None] = mapped_column(
        fk("users.id", SET_NULL), nullable=True, index=True
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    detail_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=NOW, index=True
    )


# --------------------------------------------------------------------------- repos & graph


class Repo(Base):
    __tablename__ = "repos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(fk("users.id", CASCADE), nullable=False, index=True)
    # No cascade: deleting a course must not silently delete student work.
    course_id: Mapped[int] = mapped_column(ForeignKey("courses.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[RepoStatus] = mapped_column(
        enum_col(RepoStatus, "repo_status"),
        nullable=False,
        server_default=RepoStatus.queued.value,
        index=True,
    )
    # F5: {"fatal": str | null, "parse_errors": [{"path", "message"}]}
    error: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    uploaded_at: Mapped[datetime] = now_default()


class RepoFile(Base):
    __tablename__ = "repo_files"
    __table_args__ = (UniqueConstraint("repo_id", "path"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(fk("repos.id", CASCADE), nullable=False)
    path: Mapped[str] = mapped_column(BinaryString(512), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    line_count: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(LongText, nullable=False)  # scrubbed text
    redaction_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )


class AssignmentSpec(Base):
    __tablename__ = "assignment_specs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(
        fk("repos.id", CASCADE), nullable=False, unique=True  # optional, one per repo
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content: Mapped[str] = mapped_column(LongText, nullable=False)  # <= 50 KB, checked by API


class Symbol(Base):
    __tablename__ = "symbols"
    __table_args__ = (Index(None, "repo_id", "qualname"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(fk("repos.id", CASCADE), nullable=False)
    file_id: Mapped[int] = mapped_column(fk("repo_files.id", CASCADE), nullable=False, index=True)
    qualname: Mapped[str] = mapped_column(BinaryString(512), nullable=False)
    kind: Mapped[SymbolKind] = mapped_column(enum_col(SymbolKind, "symbol_kind"), nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    is_entry_point: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=FALSE)
    entry_kind: Mapped[EntryKind | None] = mapped_column(
        enum_col(EntryKind, "entry_kind"), nullable=True
    )
    # F12: stays false unless the Runtime Tracer (stretch) is built.
    is_pure: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=FALSE)


class CallEdge(Base):
    __tablename__ = "call_edges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(fk("repos.id", CASCADE), nullable=False, index=True)
    caller_id: Mapped[int] = mapped_column(fk("symbols.id", CASCADE), nullable=False, index=True)
    # NULL when unresolved (drawn as a dashed ghost node).
    callee_id: Mapped[int | None] = mapped_column(
        fk("symbols.id", SET_NULL), nullable=True, index=True
    )
    callee_text: Mapped[str] = mapped_column(Text, nullable=False)
    resolved: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=FALSE)
    call_line: Mapped[int] = mapped_column(Integer, nullable=False)


class Feature(Base):
    __tablename__ = "features"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(fk("repos.id", CASCADE), nullable=False, index=True)
    entry_symbol_id: Mapped[int] = mapped_column(
        fk("symbols.id", CASCADE), nullable=False, index=True
    )
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)  # NULL = "pending"
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    model_named: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=FALSE)


class FeatureSymbol(Base):
    __tablename__ = "feature_symbols"

    feature_id: Mapped[int] = mapped_column(fk("features.id", CASCADE), primary_key=True)
    symbol_id: Mapped[int] = mapped_column(
        fk("symbols.id", CASCADE), primary_key=True, index=True
    )
    depth: Mapped[int] = mapped_column(Integer, nullable=False)


# --------------------------------------------------------------------------- review & scoring


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(fk("repos.id", CASCADE), nullable=False, index=True)
    feature_id: Mapped[int] = mapped_column(
        fk("features.id", CASCADE), nullable=False, index=True
    )
    symbol_id: Mapped[int] = mapped_column(fk("symbols.id", CASCADE), nullable=False, index=True)
    type: Mapped[QuestionType] = mapped_column(
        enum_col(QuestionType, "question_type"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    cite_file_id: Mapped[int] = mapped_column(
        fk("repo_files.id", CASCADE), nullable=False, index=True
    )
    cite_start: Mapped[int] = mapped_column(Integer, nullable=False)
    cite_end: Mapped[int] = mapped_column(Integer, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=FALSE)


class ReviewSession(Base):
    __tablename__ = "review_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(fk("repos.id", CASCADE), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(fk("users.id", CASCADE), nullable=False, index=True)
    started_at: Mapped[datetime] = now_default()
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    time_budget_min: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[SessionStatus] = mapped_column(
        enum_col(SessionStatus, "session_status"),
        nullable=False,
        server_default=SessionStatus.active.value,
    )
    # Focused review (POST /repos/{id}/sessions with a feature); NULL = whole repo.
    feature_id: Mapped[int | None] = mapped_column(
        fk("features.id", SET_NULL), nullable=True, index=True
    )
    # Resume after a reload or a model outage (workplan §4.4 GET /sessions/{sid} `current`):
    # the question on screen, and the answer it follows up on (NULL = not a follow-up).
    current_question_id: Mapped[int | None] = mapped_column(
        fk("questions.id", SET_NULL), nullable=True, index=True
    )
    # answers -> review_sessions -> answers is a cycle, so this FK is added after both tables exist.
    current_parent_answer_id: Mapped[int | None] = mapped_column(
        ForeignKey("answers.id", ondelete=SET_NULL, use_alter=True), nullable=True, index=True
    )


class Answer(Base):
    __tablename__ = "answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[int] = mapped_column(
        fk("review_sessions.id", CASCADE), nullable=False, index=True
    )
    question_id: Mapped[int] = mapped_column(
        fk("questions.id", CASCADE), nullable=False, index=True
    )
    parent_answer_id: Mapped[int | None] = mapped_column(
        fk("answers.id", SET_NULL), nullable=True, index=True
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # F6: NULL = "not scored".
    band: Mapped[Band | None] = mapped_column(enum_col(Band, "answer_band"), nullable=True)
    evidence_quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    # {"file_id", "path", "start", "end"} (workplan §4.4)
    evidence_cite: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    scored_by_model_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ScoreFlag(Base):
    __tablename__ = "score_flags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    answer_id: Mapped[int] = mapped_column(fk("answers.id", CASCADE), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[FlagStatus] = mapped_column(
        enum_col(FlagStatus, "flag_status"),
        nullable=False,
        server_default=FlagStatus.open.value,
        index=True,
    )
    reviewer_id: Mapped[int | None] = mapped_column(fk("users.id", SET_NULL), nullable=True)
    new_band: Mapped[Band | None] = mapped_column(enum_col(Band, "new_band"), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Mastery(Base):
    __tablename__ = "mastery"

    user_id: Mapped[int] = mapped_column(fk("users.id", CASCADE), primary_key=True)
    feature_id: Mapped[int] = mapped_column(
        fk("features.id", CASCADE), primary_key=True, index=True
    )
    band: Mapped[Band] = mapped_column(enum_col(Band, "mastery_band"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=NOW, onupdate=func.now()
    )
