"""Instructor aggregate views (V-6, workplan §3 F8).

Portable ``CREATE VIEW`` SQL for SQLite and MySQL 8. No view has a column holding ``users.id``,
``username`` or ``display_name``. The SQL is a frozen copy of ``app/instructor_views.py`` at the
time of this migration; ``tests/test_instructor.py`` checks they still match, so a change to the
views needs a new migration.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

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


def upgrade() -> None:
    for name, sql in VIEWS.items():
        op.execute(f"CREATE VIEW {name} AS {sql.strip()}")


def downgrade() -> None:
    for name in reversed(list(VIEWS)):
        op.execute(f"DROP VIEW IF EXISTS {name}")
