"""The instructor's aggregate SQL views (V-6, workplan §3 F8; spec "Roles and access control").

Instructor routes read student data only through these views. No view has a column holding
``users.id``, ``username`` or ``display_name``, so an instructor query can't return a name even
by mistake. Each is plain, portable ``CREATE VIEW`` SQL (SQLite in tests, MySQL 8 in compose).

* ``v_course_opted_in``: per course, the active students enrolled as students who opted in to
  the anonymized view (``share_with_instructor``). A course with none has no row.
* ``v_course_answer_bands``: per course, question type and band, the number of scored answers
  (``band`` not NULL) by those opted-in students on their repos in that course.
* ``v_course_answering``: per course, how many of those opted-in students have at least one
  scored answer counted in ``v_course_answer_bands``. Readiness needs ``MIN_OPTED_IN`` of them
  too, or one student's bands could be the whole class view.
* ``v_course_flags``: every disputed score with its question, citation, answer and scoring,
  keyed by the repo's course. No student, session or repo column.

Production creates the views in Alembic migration ``0002`` (the same SQL, copied there so the
migration never changes with this file; ``tests/test_instructor.py`` checks the two match). Tests
on ``Base.metadata.create_all`` get them from the ``after_create`` hook below, registered when
this module is imported (``tests/conftest.py`` and ``app.routers.instructor`` import it).
"""

from __future__ import annotations

from sqlalchemy import event, text
from sqlalchemy.engine import Connection

from app.db import Base

VIEWS: dict[str, str] = {
    "v_course_opted_in": """
SELECT e.course_id AS course_id, COUNT(*) AS opted_in_count
FROM enrollments e
JOIN users u ON u.id = e.user_id
WHERE e.course_role = 'student'
  AND u.role = 'student'
  AND u.active = 1
  AND u.share_with_instructor = 1
GROUP BY e.course_id
""",
    "v_course_answer_bands": """
SELECT r.course_id AS course_id, q.type AS question_type, a.band AS band,
       COUNT(*) AS answer_count
FROM answers a
JOIN questions q ON q.id = a.question_id
JOIN review_sessions s ON s.id = a.session_id
JOIN repos r ON r.id = s.repo_id AND r.owner_id = s.user_id
JOIN users u ON u.id = r.owner_id
JOIN enrollments e ON e.course_id = r.course_id AND e.user_id = r.owner_id
WHERE e.course_role = 'student'
  AND u.role = 'student'
  AND u.active = 1
  AND u.share_with_instructor = 1
  AND a.band IS NOT NULL
GROUP BY r.course_id, q.type, a.band
""",
    "v_course_answering": """
SELECT r.course_id AS course_id, COUNT(DISTINCT r.owner_id) AS answering_count
FROM answers a
JOIN review_sessions s ON s.id = a.session_id
JOIN repos r ON r.id = s.repo_id AND r.owner_id = s.user_id
JOIN users u ON u.id = r.owner_id
JOIN enrollments e ON e.course_id = r.course_id AND e.user_id = r.owner_id
WHERE e.course_role = 'student'
  AND u.role = 'student'
  AND u.active = 1
  AND u.share_with_instructor = 1
  AND a.band IS NOT NULL
GROUP BY r.course_id
""",
    "v_course_flags": """
SELECT f.id AS flag_id, r.course_id AS course_id, f.status AS status, f.reason AS reason,
       q.type AS question_type, q.text AS question_text, q.cite_file_id AS cite_file_id,
       q.cite_start AS cite_start, q.cite_end AS cite_end, a.text AS answer_text,
       a.band AS band, a.evidence_quote AS evidence_quote, a.evidence_cite AS evidence_cite
FROM score_flags f
JOIN answers a ON a.id = f.answer_id
JOIN questions q ON q.id = a.question_id
JOIN review_sessions s ON s.id = a.session_id
JOIN repos r ON r.id = s.repo_id
""",
}


def create_views(conn: Connection) -> None:
    for name, sql in VIEWS.items():
        conn.execute(text(f"CREATE VIEW {name} AS {sql.strip()}"))


def drop_views(conn: Connection) -> None:
    for name in reversed(list(VIEWS)):
        conn.execute(text(f"DROP VIEW IF EXISTS {name}"))


@event.listens_for(Base.metadata, "after_create")
def _after_create(target, connection: Connection, **kw) -> None:  # noqa: ANN001
    create_views(connection)


@event.listens_for(Base.metadata, "before_drop")
def _before_drop(target, connection: Connection, **kw) -> None:  # noqa: ANN001
    drop_views(connection)
