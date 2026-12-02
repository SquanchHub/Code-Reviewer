"""B-1: `alembic upgrade head` builds the schema, and the migration matches app.models."""

from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect

from alembic import command
from app.db import Base

BACKEND = Path(__file__).resolve().parents[1]
MUST_HAVE_TABLES = {
    "users", "courses", "enrollments", "audit_log", "repos", "repo_files", "assignment_specs",
    "symbols", "call_edges", "features", "feature_symbols", "questions", "review_sessions",
    "answers", "score_flags", "mastery",
}  # fmt: skip


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


def test_models_define_exactly_the_16_must_have_tables():
    assert set(Base.metadata.tables) == MUST_HAVE_TABLES


def test_single_alembic_head():
    heads = ScriptDirectory.from_config(alembic_config("sqlite://")).get_heads()
    assert len(heads) == 1, heads


def test_upgrade_head_matches_models_and_downgrade_cleans_up(tmp_path):
    url = f"sqlite:///{tmp_path / 'migrate.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) - {"alembic_version"} == MUST_HAVE_TABLES
            diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
            assert diff == [], f"0001_initial and app.models disagree: {diff}"

        command.downgrade(cfg, "base")
        with engine.connect() as conn:
            assert set(inspect(conn).get_table_names()) <= {"alembic_version"}
    finally:
        engine.dispose()
