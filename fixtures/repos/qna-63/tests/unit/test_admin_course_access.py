"""
POST /api/admin/users/{uid}/course-access commits before it returns 204.

get_db's commit runs only after the response has been sent (FastAPI 0.162,
the backend image's version), so without its own commit the route can answer
204 while the grant isn't stored yet, and the new member's next request gets
the guard's "Course N not found". Here get_db is replaced by a session that
never commits on its own, so only a commit inside the handler counts.

Run with:
    cd tests/unit && pytest test_admin_course_access.py -v
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common.dependencies import get_current_user
from app.common.exceptions import register_exception_handlers
from app.database import get_db
from app.models.course import Course, UserCourseAccess
from app.models.user import User
from app.routers import admin as admin_router

ADMIN = SimpleNamespace(id="u-admin", role="ADMIN")


class FakeDb:
    def __init__(self, existing=None):
        self.existing = existing
        self.added = []
        self.commits = 0

    async def get(self, model, key):
        return {User: SimpleNamespace(id=key), Course: SimpleNamespace(id=key)}[model]

    async def execute(self, stmt):
        return SimpleNamespace(scalar_one_or_none=lambda: self.existing)

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1


@pytest.fixture
def client_and_db():
    db = FakeDb()
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(admin_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN

    async def no_commit_db():
        yield db  # unlike get_db, commits nothing after the handler

    app.dependency_overrides[get_db] = no_commit_db
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test"), db


@pytest.mark.parametrize(
    "existing", [None, "STUDENT"], ids=["new-grant", "role-change"]
)
async def test_grant_is_committed_before_the_204(client_and_db, existing):
    client, db = client_and_db
    if existing:
        db.existing = SimpleNamespace(role=existing)
    async with client:
        r = await client.post("/api/admin/users/u-1/course-access",
                              json={"course_id": 7, "role": "STAFF"})  # fmt: skip
    assert r.status_code == 204, r.text
    assert db.commits == 1
    if existing:
        assert db.existing.role == "STAFF" and db.added == []
    else:
        [grant] = db.added
        assert isinstance(grant, UserCourseAccess)
        assert (grant.user_id, grant.course_id, grant.role) == ("u-1", 7, "STAFF")
