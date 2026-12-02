"""
RAG tables: ingestion (docs/design-rag.md §8.1, §8.6; migration 002_rag_ingestion)
and answers (§6.5, §9.3; migration 003_rag_answers).

Fetching and ingesting are separate steps: a fetch or upload produces an
immutable snapshot (`rag_snapshots` + `rag_files`), and ingestion runs read
only snapshots, so every profile can be built from byte-identical input.
Chunks themselves live only in ChromaDB (§9.1).

Two foreign keys are circular (`rag_resources.current_snapshot_id` and
`rag_ingestion_profiles.active_run_id`), so they're declared `use_alter` and
added after both tables exist. Relationships are added as code needs them.

`AiAnswerAttempt` is one row per question for its live AI answer; questions
created before 003 have none (§5). `AiAnswerCitation` is the snapshot of what
an AI post cited, kept even if the source later changes (§9.3).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.orm import Mapped, mapped_column, validates

from ..database import Base

RESOURCE_TYPES = ("syllabus", "schedule", "repository")
RESOURCE_ORIGINS = ("url", "upload")
RUN_STATUSES = ("pending", "running", "succeeded", "failed")

ATTEMPT_STATUSES = (
    "pending",
    "running",
    "answered",
    "no_match",
    "failed",
    "skipped_closed",
    "skipped_no_profile",
    "skipped_busy",
)
# Live attempt error codes (§6.5). Checked here rather than by a DB enum, so
# adding one needs no migration.
ATTEMPT_ERROR_CODES = frozenset(
    {
        "busy",
        "timeout",
        "embed_error",
        "chroma_error",
        "ollama_error",
        "model_unavailable",
        "empty_output",
        "prompt_too_long",
        "collection_gone",
        "db_error",
        "internal",
        "abandoned",
        "lease_expired",
        "stale_pending",
    }
)
CITATION_RESOURCE_TYPES = (
    "syllabus",
    "schedule",
    "repo_markdown",
    "repo_pdf",
    "historical_qa",
)
CITATION_TARGET_KINDS = ("external", "app_file", "thread")

# Stored paths are compared byte-for-byte: the database default collation is
# case- and accent-insensitive, which would make README.md and readme.md one
# file. 512 characters keeps UNIQUE(snapshot_id, path) within InnoDB's
# 3072-byte index limit under utf8mb4.
FILE_PATH_MAX_CHARS = 512
_PATH_TYPE = String(FILE_PATH_MAX_CHARS, collation="utf8mb4_bin")


class RagResource(Base):
    __tablename__ = "rag_resources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    type: Mapped[str] = mapped_column(
        Enum(*RESOURCE_TYPES, name="rag_resource_type"), nullable=False
    )
    origin: Mapped[str] = mapped_column(
        Enum(*RESOURCE_ORIGINS, name="rag_resource_origin"), nullable=False
    )
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # GitLab project path, URL-origin repositories only (§8.2).
    project_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    display_name: Mapped[str] = mapped_column(String(255), nullable=False)
    current_snapshot_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "rag_snapshots.id",
            use_alter=True,
            name="fk_rag_resources_current_snapshot",
        ),
        nullable=True,
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # No ON DELETE action, matching posts.author_user_id.
    created_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class RagSnapshot(Base):
    __tablename__ = "rag_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    resource_id: Mapped[int] = mapped_column(
        ForeignKey("rag_resources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Commit SHA (clone), sha256 of the bytes (web fetch), or sha256 of the
    # sorted (path, file sha256) manifest (upload) — §8.1.
    source_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    file_count: Mapped[int] = mapped_column(Integer, nullable=False)
    total_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Counts of skipped entries by reason, e.g. {"extension": 12}.
    skipped: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False)


class RagFile(Base):
    __tablename__ = "rag_files"

    __table_args__ = (
        UniqueConstraint("snapshot_id", "path", name="uq_rag_files_snapshot_path"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[int] = mapped_column(
        ForeignKey("rag_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    path: Mapped[str] = mapped_column(_PATH_TYPE, nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[bytes] = mapped_column(
        LargeBinary().with_variant(mysql.LONGBLOB(), "mysql"), nullable=False
    )


class RagIngestionProfile(Base):
    """An immutable ingestion configuration; only default_threshold changes (§8.6)."""

    __tablename__ = "rag_ingestion_profiles"

    __table_args__ = (
        UniqueConstraint("course_id", "name", name="uq_rag_profiles_course_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(255), nullable=False)
    query_instruction: Mapped[str] = mapped_column(Text, nullable=False)
    document_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    # {"syllabus": {"method": "sliding", "size": int, "overlap": int}, ...}
    chunking: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    default_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    active_run_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "rag_ingestion_runs.id",
            use_alter=True,
            name="fk_rag_profiles_active_run",
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class RagIngestionRun(Base):
    __tablename__ = "rag_ingestion_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("rag_ingestion_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(
        Enum(*RUN_STATUSES, name="rag_run_status"), nullable=False
    )
    # qna_p{profile_id}_r{run_id}; set right after the row gets its id.
    collection_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # {"<resource_id>": source_ref, ..., "historical_qa": "..."}
    source_refs: Mapped[dict[str, str] | None] = mapped_column(JSON, nullable=True)
    # Chunks per type and skipped_* counts.
    counts: Mapped[dict[str, int] | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RagCourseSettings(Base):
    __tablename__ = "rag_course_settings"

    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), primary_key=True
    )
    # The profile live answers use; NULL means no AI answers in this course.
    active_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("rag_ingestion_profiles.id"), nullable=True
    )


class AiAnswerAttempt(Base):
    __tablename__ = "ai_answer_attempts"
    # At most one attempt per question and one per post (§6.5).
    __table_args__ = (
        UniqueConstraint("question_id", name="uq_ai_attempts_question"),
        UniqueConstraint("post_id", name="uq_ai_attempts_post"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(
        Enum(*ATTEMPT_STATUSES, name="ai_attempt_status"), nullable=False
    )
    claim_token: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    post_id: Mapped[int | None] = mapped_column(
        ForeignKey("posts.id", ondelete="SET NULL"), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ingestion_profile: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # No FK: run rows are never deleted, and this is a historical record.
    ingestion_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    generation_model: Mapped[str | None] = mapped_column(String(255), nullable=True)
    threshold_used: Mapped[float | None] = mapped_column(Float, nullable=True)
    top_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The full text actually used, so an answer stays traceable (§6.5).
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    truncated: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    query_truncated: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    @validates("error_code")
    def _check_error_code(self, _key: str, value: str | None) -> str | None:
        if value is not None and value not in ATTEMPT_ERROR_CODES:
            raise ValueError(f"unknown attempt error_code {value!r}")
        return value


class AiAnswerCitation(Base):
    __tablename__ = "ai_answer_citations"
    __table_args__ = (UniqueConstraint("post_id", "rank", name="uq_citation_rank"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[int] = mapped_column(
        ForeignKey("posts.id", ondelete="CASCADE"), nullable=False
    )
    rank: Mapped[int] = mapped_column(SmallInteger, nullable=False)  # 1-based
    resource_type: Mapped[str] = mapped_column(
        Enum(*CITATION_RESOURCE_TYPES, name="ai_citation_resource_type"),
        nullable=False,
    )
    target_kind: Mapped[str] = mapped_column(
        Enum(*CITATION_TARGET_KINDS, name="ai_citation_target_kind"), nullable=False
    )
    source_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    open_url: Mapped[str | None] = mapped_column(String(4096), nullable=True)
    label: Mapped[str] = mapped_column(String(512), nullable=False)
    excerpt: Mapped[str] = mapped_column(Text, nullable=False)
    resource_id: Mapped[int | None] = mapped_column(
        ForeignKey("rag_resources.id"), nullable=True
    )
    snapshot_id: Mapped[int | None] = mapped_column(
        ForeignKey("rag_snapshots.id"), nullable=True
    )
    file_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    line_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    line_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frag_start: Mapped[str | None] = mapped_column(String(512), nullable=True)
    frag_end: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # No FK: the cited thread may be deleted with its course.
    question_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
