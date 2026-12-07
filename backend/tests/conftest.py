"""Shared fixtures (workplan F8).

- `db`: a fresh in-memory SQLite database per test, schema from `Base.metadata.create_all` (fast).
- `migrated_db`: a fresh SQLite file per test, schema from `alembic upgrade head` (what MySQL gets).
- `schema_db`: runs a test once on each, so model behaviour is checked against the migration too.

- `client_as(username)`: a TestClient for the full app, signed in as that user with a real
  session cookie (V-2). Router tests with their own app use `auth_helpers.cookie_header(user)`.

Tests get a random `JWT_SECRET` for the run (set before `app` is imported, because settings are
cached), so no secret-shaped literal sits in git.
"""

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path

os.environ.setdefault("JWT_SECRET", secrets.token_urlsafe(48))

import pytest
from alembic.config import Config
from auth_helpers import cookie_header
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from alembic import command
from app import (
    instructor_views,  # noqa: F401  (create_all also creates the views, V-6)
    models,  # noqa: F401  (registers every table on Base.metadata)
)
from app.auth import passwords
from app.db import Base, get_db  # importing app.db also installs the SQLite foreign-key pragma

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


@pytest.fixture(autouse=True)
def _fast_bcrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    # Cost 4 instead of 12 keeps tests fast; production hashes use passwords.BCRYPT_ROUNDS.
    monkeypatch.setattr(passwords, "BCRYPT_ROUNDS", 4)


@pytest.fixture
def client_as(db: Session) -> Iterator[Callable[[str], TestClient]]:
    """``client_as("student1")`` -> a TestClient for the full app (``app.main``) on the test
    ``db``, carrying that user's session cookie. The user must already exist in ``db``."""
    from app.main import app

    app.dependency_overrides[get_db] = lambda: db

    def make(username: str) -> TestClient:
        user = db.scalar(select(models.User).where(models.User.username == username))
        assert user is not None, f"no user {username!r} in the test database"
        return TestClient(app, headers=cookie_header(user))

    yield make
    app.dependency_overrides.pop(get_db, None)
