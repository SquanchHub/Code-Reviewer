"""
Migration 003_rag_answers on a disposable MySQL (docs/design-rag.md §5, §6.5,
§9.3, §6.10).

Never touches the dev database. The module starts its own throwaway
`mysql:8.0` container (data on tmpfs) on a private Docker network, runs
Alembic from the backend image against it, and removes both afterwards.

It checks, in order:
- upgrading a 002 database with human rows keeps them;
- the DB constraints: authorless posts only for AI, one AI post per question,
  one attempt per question and per post, unique citation ranks, cascades;
- the ORM and serializers against the real schema;
- the guarded downgrade: refused before any DDL while AI posts exist, and a
  clean return to 002's exact `posts` schema once they're gone.

Needs Docker and the built backend image (`docker compose build backend`);
see disposable.py.

Run with:
    cd tests/integration && pytest test_rag_migration_003.py -v
"""

from __future__ import annotations

import json

import pytest

from .disposable import DisposableDb
from .disposable import error_code as _error_code

@pytest.fixture(scope="module")
def db():
    disposable = DisposableDb()
    disposable.start()
    try:
        yield disposable
    finally:
        disposable.stop()


# Human data written at 002 with raw SQL (the ORM already expects 003).
_SEED_002 = """
INSERT INTO users (id, netid, display_name, role) VALUES
  ('u-staff', 'staff1', 'Staff One', 'USER'), ('u-student', 'stud1', 'Student One', 'USER');
INSERT INTO courses (id, name, semester) VALUES (1, 'CS 639', 'Fall');
INSERT INTO questions (id, course_id, author_user_id, title, body) VALUES
  (1, 1, 'u-student', 'Slip days?', 'How many?'), (2, 1, 'u-student', 'P3 due?', 'When?');
INSERT INTO posts (id, question_id, author_user_id, author_role, kind, body, is_accepted, accepted_by_user_id)
  VALUES (1, 1, 'u-staff', 'STAFF', 'ANSWER', 'Five', 1, 'u-staff'),
         (2, 1, 'u-student', 'STUDENT', 'FOLLOWUP', 'Thanks', 0, NULL);
"""


def test_upgrade_from_002_keeps_human_rows(db):
    up = db.alembic("upgrade", "002")
    assert up.returncode == 0, up.stderr
    db.sql(_SEED_002)
    db.ddl_002 = db.posts_ddl()
    db.tables_002 = db.tables()

    up = db.alembic("upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert db.revision() == "003"
    assert db.value("SELECT COUNT(*) FROM posts") == "2"
    assert db.value(
        "SELECT CONCAT_WS(',', author_user_id, author_role, is_accepted, is_hidden, "
        "IFNULL(ai_question_id, 'null')) FROM posts WHERE id = 1"
    ) == "u-staff,STAFF,1,0,null"
    assert {"ai_answer_attempts", "ai_answer_citations"} <= db.tables()
    assert db.value("SELECT COUNT(*) FROM ai_answer_attempts") == "0"  # no backfill


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        # A human post must have an author; an AI post must not (§5 CHECK).
        ("INSERT INTO posts (question_id, author_user_id, author_role, kind, body) "
         "VALUES (2, NULL, 'STUDENT', 'ANSWER', 'x')", "3819"),
        ("INSERT INTO posts (question_id, author_user_id, author_role, kind, body) "
         "VALUES (2, 'u-staff', 'AI', 'ANSWER', 'x')", "3819"),
        ("UPDATE posts SET author_user_id = NULL WHERE id = 1", "3819"),
        # hidden_by must be a real user.
        ("UPDATE posts SET hidden_by_user_id = 'nobody' WHERE id = 1", "1452"),
    ],
    ids=["human-without-author", "ai-with-author", "null-out-human-author", "hidden-by-fk"],
)
def test_invalid_authors_are_rejected(db, statement, error):
    assert _error_code(db.sql(statement, check=False)) == error


def test_one_ai_post_per_question_and_unlimited_human_posts(db):
    db.sql(
        "INSERT INTO posts (id, question_id, author_user_id, author_role, kind, body) "
        "VALUES (10, 1, NULL, 'AI', 'ANSWER', 'AI answer')"
    )
    assert db.value("SELECT ai_question_id FROM posts WHERE id = 10") == "1"
    second = db.sql(
        "INSERT INTO posts (question_id, author_user_id, author_role, kind, body) "
        "VALUES (1, NULL, 'AI', 'ANSWER', 'again')", check=False,
    )
    assert _error_code(second) == "1062"
    # Another question may have its own AI post; humans are unlimited.
    db.sql(
        "INSERT INTO posts (id, question_id, author_user_id, author_role, kind, body) "
        "VALUES (11, 2, NULL, 'AI', 'ANSWER', 'AI answer 2')"
    )
    for _ in range(3):
        db.sql(
            "INSERT INTO posts (question_id, author_user_id, author_role, kind, body) "
            "VALUES (1, 'u-student', 'STUDENT', 'ANSWER', 'human')"
        )


def test_attempt_and_citation_uniqueness(db):
    db.sql(
        "INSERT INTO ai_answer_attempts (question_id, status, post_id) VALUES (1, 'answered', 10)"
    )
    dup_question = db.sql(
        "INSERT INTO ai_answer_attempts (question_id, status) VALUES (1, 'pending')", check=False
    )
    assert _error_code(dup_question) == "1062"
    dup_post = db.sql(
        "INSERT INTO ai_answer_attempts (question_id, status, post_id) VALUES (2, 'answered', 10)",
        check=False,
    )
    assert _error_code(dup_post) == "1062"
    bad_status = db.sql(
        "INSERT INTO ai_answer_attempts (question_id, status) VALUES (2, 'bogus')", check=False
    )
    assert bad_status.returncode != 0

    db.sql(
        "INSERT INTO ai_answer_citations (post_id, `rank`, resource_type, target_kind, "
        "source_url, label, excerpt, question_id) "
        "VALUES (10, 1, 'historical_qa', 'thread', 'http://x/q/2', 'Earlier thread: P3 due?', 'Q: P3', 2)"
    )
    dup_rank = db.sql(
        "INSERT INTO ai_answer_citations (post_id, `rank`, resource_type, target_kind, "
        "source_url, label, excerpt) VALUES (10, 1, 'syllabus', 'external', 'u', 'l', 'e')",
        check=False,
    )
    assert _error_code(dup_rank) == "1062"


def test_cascades(db):
    # A throwaway question with an AI post, attempt and citation.
    db.sql(
        "INSERT INTO questions (id, course_id, author_user_id, title, body) "
        "VALUES (9, 1, 'u-student', 'Temp', 'Temp');"
        "INSERT INTO posts (id, question_id, author_user_id, author_role, kind, body) "
        "VALUES (90, 9, NULL, 'AI', 'ANSWER', 'tmp');"
        "INSERT INTO ai_answer_attempts (question_id, status, post_id) VALUES (9, 'answered', 90);"
        "INSERT INTO ai_answer_citations (post_id, `rank`, resource_type, target_kind, source_url, "
        "label, excerpt) VALUES (90, 1, 'syllabus', 'external', 'u', 'l', 'e');"
    )
    # Deleting the post keeps the attempt (post_id → NULL) and drops citations.
    db.sql("DELETE FROM posts WHERE id = 90")
    assert db.value("SELECT IFNULL(post_id, 'null') FROM ai_answer_attempts WHERE question_id = 9") == "null"
    assert db.value("SELECT COUNT(*) FROM ai_answer_citations WHERE post_id = 90") == "0"
    # Deleting the question removes its attempt.
    db.sql("DELETE FROM questions WHERE id = 9")
    assert db.value("SELECT COUNT(*) FROM ai_answer_attempts WHERE question_id = 9") == "0"


_ORM_SCRIPT = """
import asyncio, json
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.database import AsyncSessionLocal, engine
from app.models import AiAnswerAttempt, Post, User
from app.services import qa_service
engine.echo = False

async def main():
    out = {}
    async with AsyncSessionLocal() as db:
        staff = await db.get(User, "u-staff")
        # Hide question 2's AI post (staff action fields, §6.10).
        ai2 = await db.get(Post, 11)
        ai2.is_hidden, ai2.hidden_by_user_id, ai2.hidden_at = True, staff.id, datetime.now(timezone.utc)
        db.add(AiAnswerAttempt(question_id=2, status="answered", post_id=11,
                               error_code=None, embedding_model="m", generation_model="g",
                               threshold_used=0.6, top_similarity=0.8))
        await db.commit()

    async with AsyncSessionLocal() as db:
        q1 = await qa_service.get_question(db, 1, 1)
        q2 = await qa_service.get_question(db, 1, 2)
        out["staff_q1"] = qa_service.serialize_question_detail(q1, viewer_is_staff=True)
        out["student_q1"] = qa_service.serialize_question_detail(q1, viewer_is_staff=False)
        out["student_q2"] = qa_service.serialize_question_detail(q2, viewer_is_staff=False)
        out["staff_q2"] = qa_service.serialize_question_detail(q2, viewer_is_staff=True)
        out["summary_student_q2"] = qa_service.serialize_question_summary(q2, viewer_is_staff=False)
        out["summary_staff_q2"] = qa_service.serialize_question_summary(q2, viewer_is_staff=True)

    async with AsyncSessionLocal() as db:
        db.add(Post(question_id=1, author_user_id=None, author_role="AI", kind="ANSWER", body="dup"))
        try:
            await db.commit()
            out["second_ai_post"] = "accepted"
        except IntegrityError as exc:
            out["second_ai_post"] = type(exc.orig).__name__
    print("RESULT " + json.dumps(out, default=str))

asyncio.run(main())
"""


def test_orm_and_serializers_against_mysql(db):
    run = db.python(_ORM_SCRIPT)
    line = next((ln for ln in run.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, run.stderr[-3000:]
    out = json.loads(line[7:])

    ai = next(p for p in out["staff_q1"]["posts"] if p["author_role"] == "AI")
    assert ai["author"] is None
    assert ai["citations"][0]["open"] == {"kind": "thread", "question_id": 2}
    assert ai["is_hidden"] is False
    # Posts are ordered by (created_at, id).
    ids = [p["id"] for p in out["staff_q1"]["posts"]]
    assert ids == sorted(ids)
    # Question 1 has an attempt row (answered) → not pending; staff see it.
    assert out["staff_q1"]["ai_pending"] is False
    assert out["staff_q1"]["ai_attempt"]["status"] == "answered"
    # Students see no staff-only keys.
    assert "ai_attempt" not in out["student_q1"]
    assert all("is_hidden" not in p for p in out["student_q1"]["posts"])
    # Question 2's AI post is hidden: gone for students, marked for staff.
    assert [p["author_role"] for p in out["student_q2"]["posts"]] == []
    assert out["staff_q2"]["posts"][0]["is_hidden"] is True
    assert out["staff_q2"]["posts"][0]["hidden_by"]["id"] == "u-staff"
    assert out["summary_student_q2"]["post_count"] == 0
    assert out["summary_staff_q2"]["post_count"] == 1
    # The DB, not just the service, keeps one AI post per question.
    assert out["second_ai_post"] == "IntegrityError"


def test_downgrade_is_refused_before_any_ddl_while_ai_posts_exist(db):
    ddl_before, tables_before = db.posts_ddl(), db.tables()
    down = db.alembic("downgrade", "002")
    assert down.returncode != 0
    assert "Refusing to downgrade 003_rag_answers" in down.stderr
    assert db.revision() == "003"
    assert db.posts_ddl() == ddl_before
    assert db.tables() == tables_before
    assert db.value("SELECT COUNT(*) FROM posts WHERE author_role = 'AI'") == "2"


def test_downgrade_without_ai_posts_restores_002_exactly_then_upgrades_again(db):
    human_before = db.value(
        "SELECT GROUP_CONCAT(CONCAT_WS(':', id, author_user_id, author_role, kind, body) ORDER BY id) "
        "FROM posts WHERE author_role <> 'AI'"
    )
    db.sql("DELETE FROM posts WHERE author_role = 'AI'")  # the deliberate step §5 asks for
    down = db.alembic("downgrade", "002")
    assert down.returncode == 0, down.stderr
    assert db.revision() == "002"
    assert db.posts_ddl() == db.ddl_002
    assert db.tables() == db.tables_002
    assert db.value(
        "SELECT GROUP_CONCAT(CONCAT_WS(':', id, author_user_id, author_role, kind, body) ORDER BY id) "
        "FROM posts"
    ) == human_before

    up = db.alembic("upgrade", "head")
    assert up.returncode == 0, up.stderr
    assert db.revision() == "003"
