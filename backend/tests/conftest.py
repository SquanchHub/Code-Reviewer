"""Shared fixtures. `db`: a fresh in-memory SQLite database per test (workplan F8).

Vincent adds `client_as(username)` here in V-2.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401  (registers every table on Base.metadata)
from app.db import Base  # importing app.db also installs the SQLite foreign-key pragma


@pytest.fixture
def db() -> Iterator[Session]:
    # StaticPool: every connection is the same in-memory database.
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()
