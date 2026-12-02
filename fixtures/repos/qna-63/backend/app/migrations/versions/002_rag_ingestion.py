"""RAG ingestion tables (T4)

Resources, snapshots and files; ingestion profiles, runs and per-course
settings (docs/design-rag.md §8.1, §8.6). T5's 003_rag_answers chains after
this one, because ai_answer_citations references rag_resources and
rag_snapshots (§18.1).

Revision ID: 002
Revises: 001
Create Date: 2026-10-25
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision: str = "002"
down_revision: Union[str, None] = "001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "rag_resources",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "course_id",
            sa.Integer,
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "type",
            sa.Enum("syllabus", "schedule", "repository", name="rag_resource_type"),
            nullable=False,
        ),
        sa.Column(
            "origin",
            sa.Enum("url", "upload", name="rag_resource_origin"),
            nullable=False,
        ),
        sa.Column("url", sa.String(2048), nullable=True),
        sa.Column("project_path", sa.String(512), nullable=True),
        sa.Column("display_name", sa.String(255), nullable=False),
        # FK added below, once rag_snapshots exists (circular).
        sa.Column("current_snapshot_id", sa.Integer, nullable=True),
        sa.Column("archived_at", sa.DateTime, nullable=True),
        sa.Column(
            "created_by_user_id",
            sa.String(36),
            sa.ForeignKey("users.id"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
    )

    op.create_table(
        "rag_snapshots",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "resource_id",
            sa.Integer,
            sa.ForeignKey("rag_resources.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("source_ref", sa.String(64), nullable=False),
        sa.Column(
            "fetched_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column("file_count", sa.Integer, nullable=False),
        sa.Column("total_bytes", sa.BigInteger, nullable=False),
        sa.Column("skipped", sa.JSON, nullable=False),
    )
    op.create_foreign_key(
        "fk_rag_resources_current_snapshot",
        "rag_resources",
        "rag_snapshots",
        ["current_snapshot_id"],
        ["id"],
    )

    op.create_table(
        "rag_files",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "snapshot_id",
            sa.Integer,
            sa.ForeignKey("rag_snapshots.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Binary collation: paths are compared byte-for-byte (see models/rag.py).
        sa.Column("path", sa.String(512, collation="utf8mb4_bin"), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("content", mysql.LONGBLOB, nullable=False),
        sa.UniqueConstraint("snapshot_id", "path", name="uq_rag_files_snapshot_path"),
    )

    op.create_table(
        "rag_ingestion_profiles",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "course_id",
            sa.Integer,
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(50), nullable=False),
        sa.Column("embedding_model", sa.String(255), nullable=False),
        sa.Column("query_instruction", sa.Text, nullable=False),
        sa.Column("document_prefix", sa.Text, nullable=False),
        sa.Column("chunking", sa.JSON, nullable=False),
        sa.Column("default_threshold", sa.Float, nullable=False),
        # FK added below, once rag_ingestion_runs exists (circular).
        sa.Column("active_run_id", sa.Integer, nullable=True),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("course_id", "name", name="uq_rag_profiles_course_name"),
    )

    op.create_table(
        "rag_ingestion_runs",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "profile_id",
            sa.Integer,
            sa.ForeignKey("rag_ingestion_profiles.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "status",
            sa.Enum("pending", "running", "succeeded", "failed", name="rag_run_status"),
            nullable=False,
        ),
        sa.Column("collection_name", sa.String(64), nullable=True),
        sa.Column("source_refs", sa.JSON, nullable=True),
        sa.Column("counts", sa.JSON, nullable=True),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("retired_at", sa.DateTime, nullable=True),
        sa.Column(
            "created_at", sa.DateTime, nullable=False, server_default=sa.func.now()
        ),
        sa.Column("started_at", sa.DateTime, nullable=True),
        sa.Column("finished_at", sa.DateTime, nullable=True),
    )
    op.create_foreign_key(
        "fk_rag_profiles_active_run",
        "rag_ingestion_profiles",
        "rag_ingestion_runs",
        ["active_run_id"],
        ["id"],
    )

    op.create_table(
        "rag_course_settings",
        sa.Column(
            "course_id",
            sa.Integer,
            sa.ForeignKey("courses.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "active_profile_id",
            sa.Integer,
            sa.ForeignKey("rag_ingestion_profiles.id"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    # MySQL DDL isn't transactional, so check before running any DDL and never
    # delete data: uploaded snapshots can't be re-fetched (design-rag.md §5).
    count = (
        op.get_bind().execute(sa.text("SELECT COUNT(*) FROM rag_resources")).scalar()
    )
    if count:
        raise RuntimeError(
            f"Refusing to downgrade 002_rag_ingestion: rag_resources has {count} "
            "row(s). Their snapshots may be the only copy of uploaded course "
            "material and are cited by posted answers. Export or remove them "
            "deliberately first."
        )
    op.drop_constraint(
        "fk_rag_profiles_active_run", "rag_ingestion_profiles", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_rag_resources_current_snapshot", "rag_resources", type_="foreignkey"
    )
    op.drop_table("rag_course_settings")
    op.drop_table("rag_ingestion_runs")
    op.drop_table("rag_ingestion_profiles")
    op.drop_table("rag_files")
    op.drop_table("rag_snapshots")
    op.drop_table("rag_resources")
