"""B-1: `alembic upgrade head` builds the schema, and the migration matches app.models.

`compare_metadata` checks tables, columns, types, indexes and foreign keys, but not server defaults
or CHECK constraints, so those (and the ON DELETE rules, per table) are read back from the migrated
database and compared with the models here. The MySQL-only collation is checked on the offline
MySQL DDL, since tests run on SQLite.
"""

import io
import re

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from conftest import alembic_config
from sqlalchemy import Enum, create_engine, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from alembic import command
from app.db import Base

MUST_HAVE_TABLES = {
    "users", "courses", "enrollments", "audit_log", "repos", "repo_files", "assignment_specs",
    "symbols", "call_edges", "features", "feature_symbols", "questions", "review_sessions",
    "answers", "score_flags", "mastery",
}  # fmt: skip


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


@pytest.fixture
def migrated(migrated_db: Session) -> Engine:
    return migrated_db.get_bind()


def test_foreign_key_delete_rules_match_models(migrated):
    insp = inspect(migrated)
    for table in Base.metadata.sorted_tables:
        want = {
            (tuple(fk.column_keys), fk.referred_table.name): (fk.ondelete or "NO ACTION").upper()
            for fk in table.foreign_key_constraints
        }
        got = {
            (tuple(fk["constrained_columns"]), fk["referred_table"]):
                (fk.get("options", {}).get("ondelete") or "NO ACTION").upper()
            for fk in insp.get_foreign_keys(table.name)
        }  # fmt: skip
        assert got == want, table.name


def _default_text(value) -> str | None:
    if value is None:
        return None
    raw = getattr(value, "arg", value)
    raw = getattr(raw, "text", raw)
    return str(raw).strip().strip("()").strip("'\"")


def test_server_defaults_match_models(migrated):
    insp = inspect(migrated)
    for table in Base.metadata.sorted_tables:
        got = {c["name"]: _default_text(c.get("default")) for c in insp.get_columns(table.name)}
        want = {c.name: _default_text(c.server_default) for c in table.columns}
        assert got == want, table.name


def test_every_enum_column_has_its_check_constraint(migrated):
    insp = inspect(migrated)
    for table in Base.metadata.sorted_tables:
        want = {f"ck_{table.name}_{c.type.name}": c.name
                for c in table.columns if isinstance(c.type, Enum)}  # fmt: skip
        got = {ck["name"]: ck["sqltext"] for ck in insp.get_check_constraints(table.name)}
        assert set(got) == set(want), table.name
        for name, column in want.items():
            assert column in got[name], (name, got[name])


def test_mysql_ddl_compares_paths_and_qualnames_byte_for_byte():
    # MySQL's default utf8mb4 collation would treat `a.py` and `A.py` as the same path.
    cfg = alembic_config("mysql+pymysql://user@localhost/viva")
    cfg.output_buffer = io.StringIO()
    command.upgrade(cfg, "head", sql=True)
    ddl = cfg.output_buffer.getvalue()
    assert re.search(r"\bpath VARCHAR\(512\) COLLATE utf8mb4_bin NOT NULL", ddl)
    assert re.search(r"\bqualname VARCHAR\(512\) COLLATE utf8mb4_bin NOT NULL", ddl)
    # The models carry the same collation (compare_metadata runs on SQLite, so it can't see it).
    for table, column in (("repo_files", "path"), ("symbols", "qualname")):
        impl = Base.metadata.tables[table].c[column].type.dialect_impl(mysql.dialect())
        assert impl.collation == "utf8mb4_bin", (table, column)
    assert "parent_answer_id) REFERENCES answers (id) ON DELETE SET NULL" in ddl
