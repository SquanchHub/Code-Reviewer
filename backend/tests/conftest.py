"""Shared fixtures (workplan F8).

- `db`: a fresh in-memory SQLite database per test, schema from `Base.metadata.create_all` (fast).
- `migrated_db`: a fresh SQLite file per test, schema from `alembic upgrade head` (what MySQL gets).
- `schema_db`: runs a test once on each, so model behaviour is checked against the migration too.

Vincent adds `client_as(username)` here in V-2.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from alembic import command
from app import models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base  # importing app.db also installs the SQLite foreign-key pragma

BACKEND = Path(__file__).resolve().parents[1]


def alembic_config(url: str) -> Config:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    return cfg


def _session(engine: Engine) -> Iterator[Session]:
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def create_all_db() -> Iterator[Session]:
    # StaticPool: every connection is the same in-memory database.
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    yield from _session(engine)


@pytest.fixture
def db(create_all_db: Session) -> Session:
    return create_all_db


@pytest.fixture
def migrated_db(tmp_path: Path) -> Iterator[Session]:
    url = f"sqlite:///{tmp_path / 'migrated.db'}"
    command.upgrade(alembic_config(url), "head")
    yield from _session(create_engine(url))


@pytest.fixture(params=["create_all", "alembic"])
def schema_db(request: pytest.FixtureRequest) -> Session:
    name = "create_all_db" if request.param == "create_all" else "migrated_db"
    return request.getfixturevalue(name)
