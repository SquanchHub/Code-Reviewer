"""
Hiding an AI answer (docs/design-rag.md §6.10).

The service runs on in-memory posts (the question lookup is stubbed); the
route runs through the real qa router and `require_course_staff`, so the
effective-role rule is exercised: staff using the student app are students.
The database-backed version is tests/integration/test_rag_ai_posts_http.py.

Run with:
    cd tests/unit && pytest test_qa_hide.py -v
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common.dependencies import get_current_user
from app.common.exceptions import (
    ConflictError,
    NotFoundError,
    register_exception_handlers,
)
from app.database import get_db
from app.routers import qa as qa_router
from app.services import qa_service

T0 = datetime(2026, 10, 26, 12, 0, 0)
ADMIN = SimpleNamespace(
    id="u-admin", display_name="Admin", username="admin", netid=None, role="ADMIN"
)


def _post(pid, role, *, accepted=False, hidden=False):
    return SimpleNamespace(
        id=pid,
        question_id=1,
        author=None if role == "AI" else ADMIN,
        author_role=role,
        kind="ANSWER",
        body="b",
        is_accepted=accepted,
        accepted_by=ADMIN if accepted else None,
        accepted_by_user_id=ADMIN.id if accepted else None,
        accepted_at=T0 if accepted else None,
        created_at=T0,
        is_hidden=hidden,
        hidden_by=None,
        hidden_by_user_id="u-earlier" if hidden else None,
        hidden_at=T0 if hidden else None,
        citations=[],
    )


class FakeDb:
    def __init__(self):
        self.flushes = 0

    async def flush(self):
        self.flushes += 1

    async def commit(self):
        pass


@pytest.fixture
def thread(monkeypatch):
    q = SimpleNamespace(
        id=1, course_id=7, title="t", body="b", status="OPEN", author=ADMIN,
        category_links=[], closed_by=None, closed_at=None, created_at=T0,
        updated_at=T0, ai_attempt=None,
        posts=[_post(1, "STUDENT"), _post(2, "AI", accepted=True)],
    )  # fmt: skip

    async def get_question(db, course_id, question_id):
        if (course_id, question_id) != (7, 1):
            raise NotFoundError("not found")
        return q

    monkeypatch.setattr(qa_service, "_get_question", get_question)
    return q


async def test_hiding_sets_the_fields_and_keeps_acceptance(thread):
    db = FakeDb()
    await qa_service.set_post_hidden(db, 7, 1, 2, ADMIN, True)
    ai = thread.posts[1]
    assert (ai.is_hidden, ai.hidden_by_user_id) == (True, "u-admin")
    assert ai.hidden_at is not None
    assert (ai.is_accepted, ai.accepted_by_user_id) == (True, "u-admin")
    assert db.flushes == 1


async def test_hiding_again_keeps_who_hid_it_and_unhiding_clears(thread):
    ai = thread.posts[1]
    ai.is_hidden, ai.hidden_by_user_id, ai.hidden_at = True, "u-earlier", T0
    await qa_service.set_post_hidden(FakeDb(), 7, 1, 2, ADMIN, True)
    assert (ai.hidden_by_user_id, ai.hidden_at) == ("u-earlier", T0)
    await qa_service.set_post_hidden(FakeDb(), 7, 1, 2, ADMIN, False)
    assert (ai.is_hidden, ai.hidden_by_user_id, ai.hidden_at) == (False, None, None)
    assert ai.is_accepted is True


async def test_only_ai_posts_can_be_hidden(thread):
    with pytest.raises(ConflictError):
        await qa_service.set_post_hidden(FakeDb(), 7, 1, 1, ADMIN, True)
    assert thread.posts[0].is_hidden is False


@pytest.mark.parametrize(
    ("course", "question", "post"), [(7, 1, 99), (8, 1, 2), (7, 5, 2)]
)
async def test_missing_post_question_or_course_is_404(thread, course, question, post):
    with pytest.raises(NotFoundError):
        await qa_service.set_post_hidden(FakeDb(), course, question, post, ADMIN, True)


@pytest.fixture
def client(thread):
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(qa_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN  # ADMIN → STAFF
    app.dependency_overrides[get_db] = lambda: FakeDb()
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_route_hides_for_staff_and_returns_the_staff_view(client, thread):
    async with client:
        r = await client.patch(
            "/api/courses/7/questions/1/posts/2/hide", json={"is_hidden": True}
        )
    assert r.status_code == 200, r.text
    ai = r.json()["posts"][1]
    assert ai["is_hidden"] is True and ai["author"] is None


async def test_route_refuses_staff_using_the_student_app(client, thread):
    async with client:
        r = await client.patch(
            "/api/courses/7/questions/1/posts/2/hide",
            json={"is_hidden": True},
            headers={"X-App-Surface": "student"},
        )
    assert r.status_code == 403
    assert thread.posts[1].is_hidden is False


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        (
            "/api/courses/7/questions/1/posts/1/hide",
            {"is_hidden": True},
            409,
        ),  # human post
        ("/api/courses/7/questions/1/posts/99/hide", {"is_hidden": True}, 404),
        ("/api/courses/7/questions/1/posts/2/hide", {"is_hidden": "yes please"}, 422),
        ("/api/courses/7/questions/1/posts/2/hide", {"is_hidden": True, "x": 1}, 422),
    ],
)
async def test_route_errors(client, path, body, status):
    async with client:
        r = await client.patch(path, json=body)
    assert r.status_code == status, r.text
