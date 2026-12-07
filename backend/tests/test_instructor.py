"""V-6: instructor routes, the aggregate views (F8) and ``write_audit``."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import inspect, select, text

from app import instructor_views
from app import models as m
from app.audit import write_audit
from app.models import Band

MIGRATION = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0002_instructor_views.py"
)
NAME_COLUMNS = {"id", "user_id", "owner_id", "username", "display_name", "actor_id"}


class Course:
    """CS639 (taught by prof) and CS1 (taught by other). Students s1..s6 in CS639."""

    def __init__(self, db):
        self.db = db
        self.cs639 = m.Course(code="CS639", term="F26", name="Course")
        self.cs1 = m.Course(code="CS1", term="F26", name="Other")
        db.add_all([self.cs639, self.cs1])
        self.prof = self.user("prof", m.Role.instructor)
        self.other = self.user("other", m.Role.instructor)
        self.admin = self.user("root", m.Role.admin)
        self.students = [self.user(f"s{i}", m.Role.student) for i in range(1, 7)]
        db.flush()
        self.enroll(self.prof, self.cs639, "instructor")
        self.enroll(self.other, self.cs1, "instructor")
        for s in self.students:
            self.enroll(s, self.cs639, "student")
        db.flush()

    def user(self, name, role, share=False):
        u = m.User(username=name, password_hash="x", role=role, display_name=f"Name {name}",
                   share_with_instructor=share)  # fmt: skip
        self.db.add(u)
        return u

    def enroll(self, user, course, role):
        self.db.add(m.Enrollment(course_id=course.id, user_id=user.id, course_role=role))

    def opt_in(self, n):
        for s in self.students[:n]:
            s.share_with_instructor = True
        self.db.flush()

    def answer(self, student, band, qtype="why", course=None, text_="my answer"):
        """A repo, file, symbol, feature, verified question, session and answer for student."""
        db = self.db
        repo = m.Repo(owner_id=student.id, course_id=(course or self.cs639).id,
                      name=f"{student.username}-p3", status="ready")  # fmt: skip
        db.add(repo)
        db.flush()
        f = m.RepoFile(repo_id=repo.id, path="app.py", sha256="0" * 64, line_count=3,
                       content="def plan():\n    return 1\n# end\n")  # fmt: skip
        db.add(f)
        db.flush()
        sym = m.Symbol(repo_id=repo.id, file_id=f.id, qualname="app.plan", kind="function",
                       start_line=1, end_line=2, is_entry_point=True)  # fmt: skip
        db.add(sym)
        db.flush()
        feat = m.Feature(repo_id=repo.id, entry_symbol_id=sym.id)
        db.add(feat)
        db.flush()
        db.add(m.FeatureSymbol(feature_id=feat.id, symbol_id=sym.id, depth=0))
        q = m.Question(repo_id=repo.id, feature_id=feat.id, symbol_id=sym.id, type=qtype,
                       text="Why return 1?", cite_file_id=f.id, cite_start=1, cite_end=2,
                       verified=True)  # fmt: skip
        db.add(q)
        db.flush()
        s = m.ReviewSession(repo_id=repo.id, user_id=student.id, time_budget_min=20)
        db.add(s)
        db.flush()
        a = m.Answer(session_id=s.id, question_id=q.id, text=text_, band=band,
                     evidence_quote="my answer", explanation="e",
                     evidence_cite={"file_id": f.id, "path": "app.py", "start": 1,
                                    "end": 2})  # fmt: skip
        db.add(a)
        db.flush()
        return a

    def flag(self, answer, reason="I explained the cache"):
        fl = m.ScoreFlag(answer_id=answer.id, reason=reason)
        self.db.add(fl)
        self.db.flush()
        return fl


@pytest.fixture
def c(db) -> Course:
    return Course(db)


# --- views (F8) -------------------------------------------------------------------------------


def test_views_have_no_identity_columns(c):
    insp = inspect(c.db.get_bind())
    for name in instructor_views.VIEWS:
        cols = {col["name"] for col in insp.get_columns(name)}
        assert cols, name
        assert not cols & NAME_COLUMNS, (name, cols & NAME_COLUMNS)


def test_migration_sql_matches_the_app_views():
    spec = importlib.util.spec_from_file_location("mig0002", MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.VIEWS == instructor_views.VIEWS
    assert mod.down_revision == "0001"


@pytest.mark.parametrize("schema", ["create_all", "alembic"])
def test_views_work_on_both_schemas(schema, request):
    db = request.getfixturevalue("db" if schema == "create_all" else "migrated_db")
    c = Course(db)
    c.opt_in(2)
    c.answer(c.students[0], Band.weak)
    c.answer(c.students[1], Band.strong, qtype="tradeoff")
    c.answer(c.students[2], Band.strong)  # not opted in: not counted
    c.answer(c.students[0], None)  # not scored: not counted
    db.commit()
    assert db.execute(text("SELECT opted_in_count FROM v_course_opted_in")).scalar() == 2
    rows = set(db.execute(text(
        "SELECT question_type, band, answer_count FROM v_course_answer_bands"
    )).all())  # fmt: skip
    assert rows == {("why", "weak", 1), ("tradeoff", "strong", 1)}
    assert db.execute(text("SELECT answering_count FROM v_course_answering")).scalar() == 2


def test_opted_in_ignores_inactive_and_non_students(c):
    c.opt_in(3)
    c.students[0].active = False
    c.prof.share_with_instructor = True
    c.db.flush()
    assert c.db.execute(text("SELECT opted_in_count FROM v_course_opted_in")).scalar() == 2


# --- write_audit ------------------------------------------------------------------------------


def test_write_audit_adds_a_row_without_committing(c):
    row = write_audit(c.db, c.prof.id, "band_changed", "flag", 7, {"to_band": "strong"})
    assert row.id is not None
    got = c.db.get(m.AuditLog, row.id)
    assert (got.actor_id, got.action, got.target_type, got.target_id) == (
        c.prof.id, "band_changed", "flag", 7,
    )  # fmt: skip
    assert got.detail_json == {"to_band": "strong"}
    c.db.rollback()
    assert c.db.scalar(select(m.AuditLog)) is None


def test_write_audit_system_row_and_checks(c):
    assert write_audit(c.db, None, "model_error", "repo", None).actor_id is None
    with pytest.raises(ValueError):
        write_audit(c.db, None, "", "repo", 1)
    with pytest.raises(ValueError):
        write_audit(c.db, None, "x" * 65, "repo", 1)


# --- GET /instructor/courses ------------------------------------------------------------------


def test_courses_lists_only_taught_courses_with_counts(c, client_as):
    c.opt_in(3)
    c.flag(c.answer(c.students[0], Band.weak))
    resolved = c.flag(c.answer(c.students[1], Band.weak))
    resolved.status = m.FlagStatus.upheld
    c.db.commit()
    r = client_as("prof").get("/api/instructor/courses")
    assert r.status_code == 200
    assert r.json() == [{
        "id": c.cs639.id, "code": "CS639", "term": "F26", "name": "Course",
        "opted_in_count": 3, "student_count": 6, "open_flag_count": 1,
    }]  # fmt: skip
    other = client_as("other").get("/api/instructor/courses").json()
    assert [x["code"] for x in other] == ["CS1"]
    assert other[0]["open_flag_count"] == 0


@pytest.mark.parametrize("who", ["s1", "root"])
def test_instructor_routes_are_instructor_only(c, client_as, who):
    fl = c.flag(c.answer(c.students[0], Band.weak))
    c.db.commit()
    client = client_as(who)
    assert client.get("/api/instructor/courses").status_code == 403
    assert client.get(f"/api/instructor/courses/{c.cs639.id}/readiness").status_code == 403
    assert client.get(f"/api/instructor/courses/{c.cs639.id}/flags").status_code == 403
    r = client.post(f"/api/instructor/flags/{fl.id}", json={"action": "uphold", "reason": "ok"})
    assert r.status_code == 403


# --- readiness --------------------------------------------------------------------------------


def test_readiness_is_null_below_five_opted_in(c, client_as):
    c.opt_in(4)
    for s in c.students[:4]:
        c.answer(s, Band.weak)
    c.db.commit()
    r = client_as("prof").get(f"/api/instructor/courses/{c.cs639.id}/readiness")
    assert r.status_code == 200
    assert r.json() == {"opted_in_count": 4, "question_types": None}


def test_readiness_is_null_until_five_opted_in_students_have_answers(c, client_as):
    # Five opted in but one answering: the "class" counts would be that one student's bands.
    c.opt_in(6)
    c.answer(c.students[0], Band.weak)
    c.answer(c.students[1], None)  # not scored: doesn't count as answering
    c.db.commit()
    r = client_as("prof").get(f"/api/instructor/courses/{c.cs639.id}/readiness")
    assert r.json() == {"opted_in_count": 6, "question_types": None}
    for s in c.students[2:5]:
        c.answer(s, Band.strong)
    c.db.commit()
    assert client_as("prof").get(
        f"/api/instructor/courses/{c.cs639.id}/readiness"
    ).json()["question_types"] is None  # four answering
    c.answer(c.students[5], Band.partial)
    c.db.commit()
    body = client_as("prof").get(f"/api/instructor/courses/{c.cs639.id}/readiness").json()
    rows = {row["type"]: row["band_counts"] for row in body["question_types"]}
    assert rows["why"] == {"strong": 3, "partial": 1, "weak": 1, "not_yet": 0}


def test_readiness_counts_opted_in_answers_by_type(c, client_as):
    c.opt_in(5)
    c.answer(c.students[0], Band.weak, "why")
    c.answer(c.students[1], Band.weak, "why")
    c.answer(c.students[2], Band.strong, "what_if")
    c.answer(c.students[3], Band.partial, "trace")
    c.answer(c.students[4], Band.partial, "trace")
    c.answer(c.students[5], Band.strong, "why")  # s6 did not opt in
    c.answer(c.students[0], Band.strong, "why", course=c.cs1)  # another course's repo
    c.db.commit()
    body = client_as("prof").get(f"/api/instructor/courses/{c.cs639.id}/readiness").json()
    assert body["opted_in_count"] == 5
    rows = {row["type"]: row["band_counts"] for row in body["question_types"]}
    assert set(rows) == {"why", "what_if", "tradeoff", "change", "trace"}
    assert rows["why"] == {"strong": 0, "partial": 0, "weak": 2, "not_yet": 0}
    assert rows["what_if"] == {"strong": 1, "partial": 0, "weak": 0, "not_yet": 0}
    for name in ["s1", "s2", "Name s1", "-p3"]:
        assert name not in str(body)


def test_readiness_of_another_course_is_404(c, client_as):
    assert client_as("other").get(
        f"/api/instructor/courses/{c.cs639.id}/readiness"
    ).status_code == 404  # fmt: skip
    assert client_as("prof").get("/api/instructor/courses/999/readiness").status_code == 404


# --- flags ------------------------------------------------------------------------------------


def test_flags_are_anonymized_and_course_scoped(c, client_as):
    a = c.answer(c.students[0], Band.weak, "tradeoff", text_="I chose a list")
    fl = c.flag(a, reason="I did explain it")
    c.flag(c.answer(c.students[1], Band.weak, course=c.cs1))  # CS1's flag
    c.db.commit()
    r = client_as("prof").get(f"/api/instructor/courses/{c.cs639.id}/flags")
    assert r.status_code == 200
    [item] = r.json()
    assert item["id"] == fl.id
    assert item["status"] == "open"
    assert item["reason"] == "I did explain it"
    assert item["question"]["type"] == "tradeoff"
    assert item["question"]["cite"]["path"] == "app.py"
    assert item["cited_lines"] == ["def plan():", "    return 1"]
    assert item["answer"]["text"] == "I chose a list"
    assert item["answer"]["band"] == "weak"
    assert item["answer"]["evidence_cite"]["start"] == 1
    flat = r.text
    for leak in ["s1", "Name s1", "s1-p3", '"user_id"', '"username"', '"repo_id"']:
        assert leak not in flat, leak
    assert client_as("other").get(
        f"/api/instructor/courses/{c.cs639.id}/flags"
    ).status_code == 404  # fmt: skip


def test_change_band_audits_and_recomputes_mastery(c, client_as):
    a = c.answer(c.students[0], Band.weak)
    fl = c.flag(a)
    c.db.commit()
    r = client_as("prof").post(
        f"/api/instructor/flags/{fl.id}",
        json={"action": "change", "new_band": "strong", "reason": "the answer names the cache"},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"flag_id": fl.id, "status": "changed", "band": "strong"}
    c.db.expire_all()
    assert c.db.get(m.Answer, a.id).band == Band.strong
    flag = c.db.get(m.ScoreFlag, fl.id)
    assert (flag.status, flag.new_band, flag.reviewer_id) == (
        m.FlagStatus.changed, Band.strong, c.prof.id,
    )  # fmt: skip
    assert flag.resolved_at is not None
    audit = c.db.scalar(select(m.AuditLog))
    assert (audit.actor_id, audit.action, audit.target_type, audit.target_id) == (
        c.prof.id, "band_changed", "flag", fl.id,
    )  # fmt: skip
    assert audit.detail_json["from_band"] == "weak"
    assert audit.detail_json["to_band"] == "strong"
    [row] = c.db.scalars(select(m.Mastery).where(m.Mastery.user_id == c.students[0].id)).all()
    assert row.band == Band.strong
    # The student's own report sees the new band.
    report = client_as("s1").get(f"/api/repos/{c.db.get(m.ReviewSession, a.session_id).repo_id}"
                                 "/report").json()  # fmt: skip
    assert report["features"][0]["band"] == "strong"


def test_uphold_keeps_the_band_and_audits(c, client_as):
    a = c.answer(c.students[0], Band.partial)
    fl = c.flag(a)
    c.db.commit()
    r = client_as("prof").post(
        f"/api/instructor/flags/{fl.id}", json={"action": "uphold", "reason": "fair score"}
    )
    assert r.json() == {"flag_id": fl.id, "status": "upheld", "band": "partial"}
    c.db.expire_all()
    assert c.db.get(m.Answer, a.id).band == Band.partial
    audit = c.db.scalar(select(m.AuditLog))
    assert audit.action == "band_changed"
    assert audit.detail_json["decision"] == "upheld"


def test_decided_flag_cannot_be_decided_again(c, client_as):
    fl = c.flag(c.answer(c.students[0], Band.weak))
    c.db.commit()
    prof = client_as("prof")
    assert prof.post(f"/api/instructor/flags/{fl.id}",
                     json={"action": "uphold", "reason": "ok"}).status_code == 200  # fmt: skip
    r = prof.post(f"/api/instructor/flags/{fl.id}", json={"action": "uphold", "reason": "ok"})
    assert r.status_code == 409
    assert r.json()["code"] == "flag_resolved"


def test_flag_of_another_course_is_404_and_untouched(c, client_as):
    a = c.answer(c.students[0], Band.weak)
    fl = c.flag(a)
    c.db.commit()
    r = client_as("other").post(
        f"/api/instructor/flags/{fl.id}",
        json={"action": "change", "new_band": "strong", "reason": "x"},
    )
    assert r.status_code == 404
    c.db.expire_all()
    assert c.db.get(m.ScoreFlag, fl.id).status == m.FlagStatus.open
    assert c.db.get(m.Answer, a.id).band == Band.weak
    assert c.db.scalar(select(m.AuditLog)) is None
    assert client_as("prof").post(
        "/api/instructor/flags/99999", json={"action": "uphold", "reason": "x"}
    ).status_code == 404  # fmt: skip


@pytest.mark.parametrize(
    "body",
    [
        {"action": "change", "reason": "x"},  # no band
        {"action": "change", "new_band": "not_yet", "reason": "x"},
        {"action": "uphold", "new_band": "strong", "reason": "x"},
        {"action": "uphold", "reason": "   "},
        {"action": "uphold"},
        {"action": "delete", "reason": "x"},
    ],
)
def test_bad_decisions_are_422(c, client_as, body):
    fl = c.flag(c.answer(c.students[0], Band.weak))
    c.db.commit()
    assert client_as("prof").post(f"/api/instructor/flags/{fl.id}", json=body).status_code == 422
