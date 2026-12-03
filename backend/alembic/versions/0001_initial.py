"""Initial schema: the 16 must-have tables from docs/spec.md (Data model).

Generated with `alembic revision --autogenerate` against app.models, then tidied by hand:
portable server defaults (CURRENT_TIMESTAMP), plain create_index, and a downgrade that drops tables
in reverse dependency order. review_sessions.current_parent_answer_id closes a cycle with answers,
so its foreign key is added after both tables exist (batch mode, which SQLite needs) and dropped
first on downgrade. tests/test_migrations.py checks this file matches the models.

Revision ID: 0001
Revises:
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import mysql

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Case- and accent-sensitive on MySQL (default utf8mb4 collation is neither); plain on SQLite.
BINARY_512 = sa.String(length=512).with_variant(
    mysql.VARCHAR(length=512, collation="utf8mb4_bin"), "mysql"
)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "role",
            sa.Enum(
                "student",
                "instructor",
                "admin",
                name="role",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("display_name", sa.String(length=128), nullable=False),
        sa.Column(
            "share_with_instructor", sa.Boolean(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("active", sa.Boolean(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )
    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.Integer(), nullable=True),
        sa.Column("detail_json", sa.JSON(), nullable=True),
        sa.Column("at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["users.id"],
            name=op.f("fk_audit_log_actor_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
    )
    op.create_index(op.f("ix_audit_log_action"), "audit_log", ["action"])
    op.create_index(op.f("ix_audit_log_actor_id"), "audit_log", ["actor_id"])
    op.create_index(op.f("ix_audit_log_at"), "audit_log", ["at"])

    op.create_table(
        "courses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("term", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name=op.f("fk_courses_created_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_courses")),
        sa.UniqueConstraint("code", "term", name=op.f("uq_courses_code_term")),
    )
    op.create_table(
        "enrollments",
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "course_role",
            sa.Enum(
                "student",
                "instructor",
                name="course_role",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["course_id"],
            ["courses.id"],
            name=op.f("fk_enrollments_course_id_courses"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_enrollments_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("course_id", "user_id", name=op.f("pk_enrollments")),
    )
    op.create_index(op.f("ix_enrollments_user_id"), "enrollments", ["user_id"])

    op.create_table(
        "repos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "queued",
                "scrubbing",
                "parsing",
                "ready",
                "failed",
                name="repo_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("error", sa.JSON(), nullable=True),
        sa.Column("file_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "uploaded_at",
            sa.DateTime(),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["course_id"], ["courses.id"], name=op.f("fk_repos_course_id_courses")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["users.id"], name=op.f("fk_repos_owner_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repos")),
    )
    op.create_index(op.f("ix_repos_course_id"), "repos", ["course_id"])
    op.create_index(op.f("ix_repos_owner_id"), "repos", ["owner_id"])
    op.create_index(op.f("ix_repos_status"), "repos", ["status"])

    op.create_table(
        "assignment_specs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("content", sa.Text().with_variant(mysql.LONGTEXT(), "mysql"), nullable=False),
        sa.ForeignKeyConstraint(
            ["repo_id"],
            ["repos.id"],
            name=op.f("fk_assignment_specs_repo_id_repos"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_assignment_specs")),
        sa.UniqueConstraint("repo_id", name=op.f("uq_assignment_specs_repo_id")),
    )
    op.create_table(
        "repo_files",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("path", BINARY_512, nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text().with_variant(mysql.LONGTEXT(), "mysql"), nullable=False),
        sa.Column("redaction_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_repo_files_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repo_files")),
        sa.UniqueConstraint("repo_id", "path", name=op.f("uq_repo_files_repo_id_path")),
    )
    op.create_table(
        "review_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column(
            "started_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False
        ),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("time_budget_min", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "active",
                "ended",
                name="session_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="active",
            nullable=False,
        ),
        sa.Column("feature_id", sa.Integer(), nullable=True),
        sa.Column("current_question_id", sa.Integer(), nullable=True),
        sa.Column("current_parent_answer_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["repo_id"],
            ["repos.id"],
            name=op.f("fk_review_sessions_repo_id_repos"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_review_sessions_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review_sessions")),
    )
    op.create_index(op.f("ix_review_sessions_repo_id"), "review_sessions", ["repo_id"])
    op.create_index(op.f("ix_review_sessions_user_id"), "review_sessions", ["user_id"])
    op.create_index(op.f("ix_review_sessions_feature_id"), "review_sessions", ["feature_id"])
    op.create_index(
        op.f("ix_review_sessions_current_question_id"), "review_sessions", ["current_question_id"]
    )
    op.create_index(
        op.f("ix_review_sessions_current_parent_answer_id"),
        "review_sessions",
        ["current_parent_answer_id"],
    )

    op.create_table(
        "symbols",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("file_id", sa.Integer(), nullable=False),
        sa.Column("qualname", BINARY_512, nullable=False),
        sa.Column(
            "kind",
            sa.Enum(
                "function",
                "method",
                "class",
                name="symbol_kind",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("start_line", sa.Integer(), nullable=False),
        sa.Column("end_line", sa.Integer(), nullable=False),
        sa.Column("is_entry_point", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "entry_kind",
            sa.Enum(
                "route",
                "main",
                "cli",
                name="entry_kind",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=True,
        ),
        sa.Column("is_pure", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["repo_files.id"],
            name=op.f("fk_symbols_file_id_repo_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_symbols_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_symbols")),
    )
    op.create_index(op.f("ix_symbols_file_id"), "symbols", ["file_id"])
    op.create_index(op.f("ix_symbols_repo_id_qualname"), "symbols", ["repo_id", "qualname"])

    op.create_table(
        "call_edges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("caller_id", sa.Integer(), nullable=False),
        sa.Column("callee_id", sa.Integer(), nullable=True),
        sa.Column("callee_text", sa.Text(), nullable=False),
        sa.Column("resolved", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.Column("call_line", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["callee_id"],
            ["symbols.id"],
            name=op.f("fk_call_edges_callee_id_symbols"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["caller_id"],
            ["symbols.id"],
            name=op.f("fk_call_edges_caller_id_symbols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_call_edges_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_call_edges")),
    )
    op.create_index(op.f("ix_call_edges_callee_id"), "call_edges", ["callee_id"])
    op.create_index(op.f("ix_call_edges_caller_id"), "call_edges", ["caller_id"])
    op.create_index(op.f("ix_call_edges_repo_id"), "call_edges", ["repo_id"])

    op.create_table(
        "features",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("entry_symbol_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("model_named", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["entry_symbol_id"],
            ["symbols.id"],
            name=op.f("fk_features_entry_symbol_id_symbols"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_features_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_features")),
    )
    op.create_index(op.f("ix_features_entry_symbol_id"), "features", ["entry_symbol_id"])
    op.create_index(op.f("ix_features_repo_id"), "features", ["repo_id"])

    op.create_table(
        "feature_symbols",
        sa.Column("feature_id", sa.Integer(), nullable=False),
        sa.Column("symbol_id", sa.Integer(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["feature_id"],
            ["features.id"],
            name=op.f("fk_feature_symbols_feature_id_features"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["symbol_id"],
            ["symbols.id"],
            name=op.f("fk_feature_symbols_symbol_id_symbols"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("feature_id", "symbol_id", name=op.f("pk_feature_symbols")),
    )
    op.create_index(op.f("ix_feature_symbols_symbol_id"), "feature_symbols", ["symbol_id"])

    op.create_table(
        "mastery",
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("feature_id", sa.Integer(), nullable=False),
        sa.Column(
            "band",
            sa.Enum(
                "strong",
                "partial",
                "weak",
                "not_yet",
                name="mastery_band",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column(
            "updated_at", sa.DateTime(), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["feature_id"],
            ["features.id"],
            name=op.f("fk_mastery_feature_id_features"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_mastery_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "feature_id", name=op.f("pk_mastery")),
    )
    op.create_index(op.f("ix_mastery_feature_id"), "mastery", ["feature_id"])

    op.create_table(
        "questions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("feature_id", sa.Integer(), nullable=False),
        sa.Column("symbol_id", sa.Integer(), nullable=False),
        sa.Column(
            "type",
            sa.Enum(
                "why",
                "what_if",
                "tradeoff",
                "change",
                "trace",
                name="question_type",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("cite_file_id", sa.Integer(), nullable=False),
        sa.Column("cite_start", sa.Integer(), nullable=False),
        sa.Column("cite_end", sa.Integer(), nullable=False),
        sa.Column("verified", sa.Boolean(), server_default=sa.text("0"), nullable=False),
        sa.ForeignKeyConstraint(
            ["cite_file_id"],
            ["repo_files.id"],
            name=op.f("fk_questions_cite_file_id_repo_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["feature_id"],
            ["features.id"],
            name=op.f("fk_questions_feature_id_features"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_questions_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["symbol_id"],
            ["symbols.id"],
            name=op.f("fk_questions_symbol_id_symbols"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_questions")),
    )
    op.create_index(op.f("ix_questions_cite_file_id"), "questions", ["cite_file_id"])
    op.create_index(op.f("ix_questions_feature_id"), "questions", ["feature_id"])
    op.create_index(op.f("ix_questions_repo_id"), "questions", ["repo_id"])
    op.create_index(op.f("ix_questions_symbol_id"), "questions", ["symbol_id"])

    op.create_table(
        "answers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("session_id", sa.Integer(), nullable=False),
        sa.Column("question_id", sa.Integer(), nullable=False),
        sa.Column("parent_answer_id", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "band",
            sa.Enum(
                "strong",
                "partial",
                "weak",
                "not_yet",
                name="answer_band",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=True,
        ),
        sa.Column("evidence_quote", sa.Text(), nullable=True),
        sa.Column("evidence_cite", sa.JSON(), nullable=True),
        sa.Column("explanation", sa.Text(), nullable=True),
        sa.Column("scored_by_model_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["parent_answer_id"],
            ["answers.id"],
            name=op.f("fk_answers_parent_answer_id_answers"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name=op.f("fk_answers_question_id_questions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["review_sessions.id"],
            name=op.f("fk_answers_session_id_review_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_answers")),
    )
    op.create_index(op.f("ix_answers_parent_answer_id"), "answers", ["parent_answer_id"])
    op.create_index(op.f("ix_answers_question_id"), "answers", ["question_id"])
    op.create_index(op.f("ix_answers_session_id"), "answers", ["session_id"])

    # review_sessions was created before features, questions and answers exist.
    with op.batch_alter_table("review_sessions") as batch:
        batch.create_foreign_key(
            op.f("fk_review_sessions_feature_id_features"),
            "features",
            ["feature_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_foreign_key(
            op.f("fk_review_sessions_current_question_id_questions"),
            "questions",
            ["current_question_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_foreign_key(
            op.f("fk_review_sessions_current_parent_answer_id_answers"),
            "answers",
            ["current_parent_answer_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "score_flags",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("answer_id", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "open",
                "upheld",
                "changed",
                name="flag_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="open",
            nullable=False,
        ),
        sa.Column("reviewer_id", sa.Integer(), nullable=True),
        sa.Column(
            "new_band",
            sa.Enum(
                "strong",
                "partial",
                "weak",
                "not_yet",
                name="new_band",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=True,
        ),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["answer_id"],
            ["answers.id"],
            name=op.f("fk_score_flags_answer_id_answers"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["reviewer_id"],
            ["users.id"],
            name=op.f("fk_score_flags_reviewer_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_score_flags")),
    )
    op.create_index(op.f("ix_score_flags_answer_id"), "score_flags", ["answer_id"])
    op.create_index(op.f("ix_score_flags_status"), "score_flags", ["status"])


def downgrade() -> None:
    with op.batch_alter_table("review_sessions") as batch:
        batch.drop_constraint(
            op.f("fk_review_sessions_current_parent_answer_id_answers"), type_="foreignkey"
        )
        batch.drop_constraint(
            op.f("fk_review_sessions_current_question_id_questions"), type_="foreignkey"
        )
        batch.drop_constraint(op.f("fk_review_sessions_feature_id_features"), type_="foreignkey")
    op.drop_table("score_flags")
    op.drop_table("answers")
    op.drop_table("questions")
    op.drop_table("mastery")
    op.drop_table("feature_symbols")
    op.drop_table("features")
    op.drop_table("call_edges")
    op.drop_table("symbols")
    op.drop_table("review_sessions")
    op.drop_table("repo_files")
    op.drop_table("assignment_specs")
    op.drop_table("repos")
    op.drop_table("enrollments")
    op.drop_table("courses")
    op.drop_table("audit_log")
    op.drop_table("users")
