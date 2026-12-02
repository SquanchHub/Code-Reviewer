"""RAG answers: AI author identity, hide flag, attempts and citations (T5)

- posts: `AI` author role with a NULL author for AI posts only (CHECK), at
  most one AI post per question (generated column + unique key), and the
  staff hide flag (docs/design-rag.md §5, §6.10).
- ai_answer_attempts: one row per question for the live answer (§6.5).
- ai_answer_citations: the posted citation snapshots (§9.3). Chains after
  002 because citations reference rag_resources and rag_snapshots (§18.1).

Hand-written MySQL: autogenerate detects neither CHECK constraints nor the
generated column. Pre-existing questions get no attempt row (no backfill).

Revision ID: 003
Revises: 002
Create Date: 2026-10-26
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "003"
down_revision: Union[str, None] = "002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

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
RESOURCE_TYPES = ("syllabus", "schedule", "repo_markdown", "repo_pdf", "historical_qa")
TARGET_KINDS = ("external", "app_file", "thread")


def upgrade() -> None:
    # posts (§5): each statement as verified on a throwaway 8.0.46 container.
    op.execute(
        "ALTER TABLE posts MODIFY author_role ENUM('STUDENT','STAFF','AI') NOT NULL, "
        "ALGORITHM=INSTANT"
    )
    op.execute("ALTER TABLE posts MODIFY author_user_id VARCHAR(36) NULL")
    op.execute(
        "ALTER TABLE posts ADD CONSTRAINT ck_posts_ai_author "
        "CHECK ((author_role = 'AI') = (author_user_id IS NULL))"
    )
    op.execute(
        "ALTER TABLE posts ADD COLUMN ai_question_id INT "
        "GENERATED ALWAYS AS (IF(author_role = 'AI', question_id, NULL)) VIRTUAL, "
        "ADD UNIQUE KEY uq_posts_one_ai_answer (ai_question_id)"
    )
    op.execute(
        "ALTER TABLE posts ADD COLUMN is_hidden BOOLEAN NOT NULL DEFAULT FALSE, "
        "ADD COLUMN hidden_by_user_id VARCHAR(36) NULL, "
        "ADD COLUMN hidden_at DATETIME NULL, "
        "ADD CONSTRAINT fk_posts_hidden_by FOREIGN KEY (hidden_by_user_id) "
        "REFERENCES users(id)"
    )

    op.create_table(
        "ai_answer_attempts",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "question_id",
            sa.Integer,
            sa.ForeignKey("questions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum(*ATTEMPT_STATUSES, name="ai_attempt_status"),
            nullable=False,
        ),
        sa.Column("claim_token", sa.CHAR(36), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime, nullable=True),
        sa.Column(
            "post_id",
            sa.Integer,
            sa.ForeignKey("posts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("ingestion_profile", sa.String(50), nullable=True),
        # No FK: run rows are never deleted, and this is a historical record.
        sa.Column("ingestion_run_id", sa.Integer, nullable=True),
        sa.Column("embedding_model", sa.String(255), nullable=True),
        sa.Column("generation_model", sa.String(255), nullable=True),
        sa.Column("threshold_used", sa.Float, nullable=True),
        sa.Column("top_similarity", sa.Float, nullable=True),
        sa.Column("system_prompt", sa.Text, nullable=True),
        sa.Column("truncated", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column(
            "query_truncated", sa.Boolean, nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime, nullable=True),
        sa.Column("finished_at", sa.DateTime, nullable=True),
        sa.UniqueConstraint("question_id", name="uq_ai_attempts_question"),
        sa.UniqueConstraint("post_id", name="uq_ai_attempts_post"),
    )

    op.create_table(
        "ai_answer_citations",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "post_id",
            sa.Integer,
            sa.ForeignKey("posts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rank", sa.SmallInteger, nullable=False),
        sa.Column(
            "resource_type",
            sa.Enum(*RESOURCE_TYPES, name="ai_citation_resource_type"),
            nullable=False,
        ),
        sa.Column(
            "target_kind",
            sa.Enum(*TARGET_KINDS, name="ai_citation_target_kind"),
            nullable=False,
        ),
        sa.Column("source_url", sa.String(2048), nullable=False),
        sa.Column("open_url", sa.String(4096), nullable=True),
        sa.Column("label", sa.String(512), nullable=False),
        sa.Column("excerpt", sa.Text, nullable=False),
        sa.Column(
            "resource_id",
            sa.Integer,
            sa.ForeignKey("rag_resources.id"),
            nullable=True,
        ),
        sa.Column(
            "snapshot_id",
            sa.Integer,
            sa.ForeignKey("rag_snapshots.id"),
            nullable=True,
        ),
        sa.Column("file_path", sa.String(1024), nullable=True),
        sa.Column("line_start", sa.Integer, nullable=True),
        sa.Column("line_end", sa.Integer, nullable=True),
        sa.Column("page", sa.Integer, nullable=True),
        sa.Column("frag_start", sa.String(512), nullable=True),
        sa.Column("frag_end", sa.String(512), nullable=True),
        # No FK: the cited thread may be deleted with its course.
        sa.Column("question_id", sa.Integer, nullable=True),
        sa.UniqueConstraint("post_id", "rank", name="uq_citation_rank"),
    )


def downgrade() -> None:
    # MySQL DDL isn't transactional: a failing downgrade would leave the schema
    # half-reverted. So check before any DDL, and never delete posts (§5).
    count = (
        op.get_bind()
        .execute(sa.text("SELECT COUNT(*) FROM posts WHERE author_role = 'AI'"))
        .scalar()
    )
    if count:
        raise RuntimeError(
            f"Refusing to downgrade 003_rag_answers: posts has {count} AI-authored "
            "post(s), which have no author and can't exist under 002's schema. "
            "Deal with them deliberately first; this migration never deletes posts."
        )
    op.drop_table("ai_answer_citations")
    op.drop_table("ai_answer_attempts")
    op.execute(
        "ALTER TABLE posts DROP FOREIGN KEY fk_posts_hidden_by, "
        "DROP COLUMN hidden_at, DROP COLUMN hidden_by_user_id, DROP COLUMN is_hidden"
    )
    op.execute(
        "ALTER TABLE posts DROP INDEX uq_posts_one_ai_answer, DROP COLUMN ai_question_id"
    )
    op.execute("ALTER TABLE posts DROP CHECK ck_posts_ai_author")
    op.execute("ALTER TABLE posts MODIFY author_user_id VARCHAR(36) NOT NULL")
    op.execute("ALTER TABLE posts MODIFY author_role ENUM('STUDENT','STAFF') NOT NULL")
