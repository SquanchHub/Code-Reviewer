"""
Null-safe, role-aware thread serialization (docs/design-rag.md §5, §6.1, §6.10).

- AI posts serialize with `author: null`; human posts are unchanged.
- Citations come out in the §6.1 shape for all three target kinds.
- Staff-only keys (`is_hidden`, `hidden_by`, `hidden_at`, `ai_attempt`) are
  absent, not null, for everyone else, including staff using the student app.
- Hidden AI posts disappear for non-staff from detail, post_count and
  has_accepted_answer.
- A question with no attempt row (created before 003) is not pending.

The route tests go through the real qa router, `require_course_member` and
`response_model_exclude_unset`, with the service layer stubbed. The same
serializers run against real MySQL in
tests/integration/test_rag_migration_003.py.

Run with:
    cd tests/unit && pytest test_qa_serialization.py -v
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common.dependencies import get_current_user
from app.common.exceptions import register_exception_handlers
from app.database import get_db
from app.routers import qa as qa_router
from app.schemas.qa import AttemptSummary
from app.services import qa_service

T0 = datetime(2026, 10, 26, 12, 0, 0)
STAFF_USER = SimpleNamespace(
    id="u-staff", display_name="Staff One", username=None, netid="s1", role="ADMIN"
)
STUDENT_USER = SimpleNamespace(
    id="u-stud", display_name="Student One", username=None, netid="t1", role="USER"
)
STAFF_ONLY_POST_KEYS = {"is_hidden", "hidden_by", "hidden_at"}


def post(pid, *, role="STAFF", author=STAFF_USER, kind="ANSWER", body="text",
         accepted=False, hidden=False, citations=()):  # fmt: skip
    return SimpleNamespace(
        id=pid,
        question_id=1,
        author=author,
        author_role=role,
        kind=kind,
        body=body,
        is_accepted=accepted,
        accepted_by=STAFF_USER if accepted else None,
        accepted_at=T0 if accepted else None,
        created_at=T0,
        is_hidden=hidden,
        hidden_by=STAFF_USER if hidden else None,
        hidden_at=T0 if hidden else None,
        citations=list(citations),
    )


def citation(cid, rank, target_kind, resource_type, **fields):
    base = dict(
        id=cid,
        rank=rank,
        target_kind=target_kind,
        resource_type=resource_type,
        label=f"label {rank}",
        excerpt=f"excerpt {rank}",
        open_url=None,
        line_start=None,
        line_end=None,
        page=None,
        question_id=None,
    )
    return SimpleNamespace(**{**base, **fields})


def attempt(status="answered", **fields):
    base = dict(
        status=status,
        error_code=None,
        ingestion_profile="sliding-window",
        embedding_model="sentence-transformers/all-MiniLM-L6-v2",
        generation_model="qwen2.5:1.5b",
        threshold_used=0.6,
        top_similarity=0.71,
        truncated=False,
        query_truncated=False,
        finished_at=T0,
        system_prompt="SECRET PROMPT TEXT",
    )
    return SimpleNamespace(**{**base, **fields})


def question(posts, ai_attempt=None):
    return SimpleNamespace(
        id=1,
        course_id=7,
        title="Slip days?",
        body="How many?",
        status="OPEN",
        author=STUDENT_USER,
        category_links=[],
        posts=posts,
        closed_by=None,
        closed_at=None,
        created_at=T0,
        updated_at=T0,
        ai_attempt=ai_attempt,
    )


AI_CITATIONS = [
    citation(
        1,
        1,
        "external",
        "repo_markdown",
        open_url="https://git/x/-/blob/abc/a.md?plain=1#L3-9",
    ),
    citation(2, 2, "app_file", "repo_markdown", line_start=3, line_end=9),
    citation(3, 3, "app_file", "repo_pdf", page=4),
    citation(4, 4, "app_file", "syllabus"),
    citation(5, 5, "thread", "historical_qa", question_id=42),
]


# --- serializers ---------------------------------------------------------------


def test_ai_post_has_null_author_and_human_post_is_unchanged():
    ai = post(2, role="AI", author=None, citations=AI_CITATIONS)
    human = post(1)
    assert qa_service.serialize_post(ai, viewer_is_staff=False)["author"] is None
    data = qa_service.serialize_post(human, viewer_is_staff=False)
    assert data["author"] == {"id": "u-staff", "display_name": "Staff One"}
    assert data["citations"] == []
    assert STAFF_ONLY_POST_KEYS.isdisjoint(data)


def test_citations_follow_the_design_shape_for_every_target_kind():
    data = qa_service.serialize_post(
        post(2, role="AI", author=None, citations=AI_CITATIONS), viewer_is_staff=False
    )
    opens = [c["open"] for c in data["citations"]]
    assert opens == [
        {"kind": "external", "url": "https://git/x/-/blob/abc/a.md?plain=1#L3-9"},
        {
            "kind": "app_file",
            "citation_id": 2,
            "view": "lines",
            "lines": {"start": 3, "end": 9},
        },
        {"kind": "app_file", "citation_id": 3, "view": "pdf", "page": 4},
        {"kind": "app_file", "citation_id": 4, "view": "text"},
        {"kind": "thread", "question_id": 42},
    ]
    assert [c["rank"] for c in data["citations"]] == [1, 2, 3, 4, 5]
    assert set(data["citations"][0]) == {
        "rank",
        "resource_type",
        "label",
        "excerpt",
        "open",
    }


def test_staff_get_hide_fields_and_attempt_diagnostics_but_not_the_prompt():
    q = question([post(1), post(2, role="AI", author=None, hidden=True)], attempt())
    data = qa_service.serialize_question_detail(q, viewer_is_staff=True)
    assert [p["id"] for p in data["posts"]] == [1, 2]
    hidden = data["posts"][1]
    assert hidden["is_hidden"] is True and hidden["hidden_by"]["id"] == "u-staff"
    assert data["ai_attempt"]["status"] == "answered"
    assert "system_prompt" not in data["ai_attempt"]
    assert set(data["ai_attempt"]) == set(AttemptSummary.model_fields)


def test_students_never_see_hidden_posts_or_staff_only_keys():
    accepted_hidden_ai = post(2, role="AI", author=None, accepted=True, hidden=True)
    q = question(
        [post(1, role="STUDENT", author=STUDENT_USER), accepted_hidden_ai], attempt()
    )
    detail = qa_service.serialize_question_detail(q, viewer_is_staff=False)
    assert [p["id"] for p in detail["posts"]] == [1]
    assert "ai_attempt" not in detail
    assert all(STAFF_ONLY_POST_KEYS.isdisjoint(p) for p in detail["posts"])

    summary = qa_service.serialize_question_summary(q, viewer_is_staff=False)
    assert summary["post_count"] == 1
    assert summary["has_accepted_answer"] is False  # the accepted answer is hidden
    staff_summary = qa_service.serialize_question_summary(q, viewer_is_staff=True)
    assert (staff_summary["post_count"], staff_summary["has_accepted_answer"]) == (
        2,
        True,
    )


@pytest.mark.parametrize(
    ("ai_attempt", "pending"),
    [
        (None, False),  # pre-existing question: no attempt row
        (attempt("pending"), True),
        (attempt("running"), True),
        (attempt("answered"), False),
        (attempt("no_match"), False),
        (attempt("failed", error_code="ollama_error"), False),
        (attempt("skipped_no_profile"), False),
    ],
)
def test_ai_pending_is_exactly_pending_or_running(ai_attempt, pending):
    q = question([post(1)], ai_attempt)
    assert (
        qa_service.serialize_question_detail(q, viewer_is_staff=False)["ai_pending"]
        is pending
    )
    staff = qa_service.serialize_question_detail(q, viewer_is_staff=True)
    assert staff["ai_pending"] is pending
    assert (staff["ai_attempt"] is None) is (ai_attempt is None)


def test_human_only_thread_keeps_its_existing_fields():
    q = question(
        [
            post(1, accepted=True),
            post(2, role="STUDENT", author=STUDENT_USER, kind="FOLLOWUP"),
        ]
    )
    data = qa_service.serialize_question_detail(q, viewer_is_staff=False)
    assert data["posts"][0]["is_accepted"] is True
    assert data["posts"][0]["accepted_by"]["id"] == "u-staff"
    assert data["ai_pending"] is False
    expected = {"id", "course_id", "title", "body", "status", "author", "categories",
                "posts", "closed_by", "closed_at", "created_at", "updated_at", "ai_pending"}  # fmt: skip
    assert set(data) == expected


# --- through the real routes ------------------------------------------------------


@pytest.fixture
def client_for(monkeypatch):
    """An ASGI client on the real qa router, with the service layer stubbed."""
    thread = question(
        [
            post(1, role="STUDENT", author=STUDENT_USER),
            post(2, role="AI", author=None, citations=AI_CITATIONS[1:3]),
            post(3, role="AI", author=None, hidden=True),
        ],
        attempt(),
    )

    async def get_question(db, course_id, question_id):
        return thread

    async def list_questions(db, course_id, *args):
        return [thread]

    monkeypatch.setattr(qa_service, "get_question", get_question)
    monkeypatch.setattr(qa_service, "list_questions", list_questions)

    def make(user):
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(qa_router.router, prefix="/api")
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: None
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    return make


async def test_route_gives_staff_the_staff_view(client_for):
    async with client_for(STAFF_USER) as client:  # ADMIN → effective STAFF
        r = await client.get("/api/courses/7/questions/1")
    assert r.status_code == 200, r.text
    body = r.json()
    assert [p["id"] for p in body["posts"]] == [1, 2, 3]
    assert body["posts"][2]["is_hidden"] is True
    assert body["ai_attempt"]["generation_model"] == "qwen2.5:1.5b"
    ai = body["posts"][1]
    assert ai["author"] is None and ai["author_role"] == "AI"
    # Optional citation keys that weren't set stay absent.
    assert ai["citations"][0]["open"] == {
        "kind": "app_file",
        "citation_id": 2,
        "view": "lines",
        "lines": {"start": 3, "end": 9},
    }
    assert ai["citations"][1]["open"] == {
        "kind": "app_file",
        "citation_id": 3,
        "view": "pdf",
        "page": 4,
    }


async def test_route_gives_staff_on_the_student_app_the_student_view(client_for):
    async with client_for(STAFF_USER) as client:
        r = await client.get(
            "/api/courses/7/questions/1", headers={"X-App-Surface": "student"}
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert [p["id"] for p in body["posts"]] == [1, 2]
    assert "ai_attempt" not in body
    assert all(STAFF_ONLY_POST_KEYS.isdisjoint(p) for p in body["posts"])
    # Existing nullable fields keep being sent as null.
    assert body["closed_by"] is None and body["posts"][0]["accepted_by"] is None
    assert body["ai_pending"] is False


async def test_route_list_counts_hidden_posts_for_staff_only(client_for):
    async with client_for(STAFF_USER) as client:
        staff = (await client.get("/api/courses/7/questions")).json()
        student = (
            await client.get(
                "/api/courses/7/questions", headers={"X-App-Surface": "student"}
            )
        ).json()
    assert staff[0]["post_count"] == 3
    assert student[0]["post_count"] == 2
