"""B-1: cascades, F5/F12 defaults and portable enum CHECKs, on SQLite with foreign keys on.

Every test runs twice: on a schema from `create_all` and on one from `alembic upgrade head`.
"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models as m


@pytest.fixture
def db(schema_db: Session) -> Session:
    return schema_db


def count(db: Session, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def make_user(db: Session, username: str, role: m.Role = m.Role.student) -> m.User:
    user = m.User(username=username, password_hash="x", role=role, display_name=username)
    db.add(user)
    db.flush()
    return user


def make_world(db: Session) -> dict:
    """One student with one fully populated repo, plus an instructor and an admin."""
    admin = make_user(db, "admin1", m.Role.admin)
    prof = make_user(db, "prof1", m.Role.instructor)
    student = make_user(db, "student1")
    course = m.Course(code="CS639", term="fa26", name="AI coding", created_by=admin.id)
    db.add(course)
    db.flush()
    db.add_all([
        m.Enrollment(course_id=course.id, user_id=student.id, course_role=m.CourseRole.student),
        m.Enrollment(course_id=course.id, user_id=prof.id, course_role=m.CourseRole.instructor),
    ])  # fmt: skip
    repo = m.Repo(owner_id=student.id, course_id=course.id, name="p3")
    db.add(repo)
    db.flush()
    f = m.RepoFile(repo_id=repo.id, path="api/routes.py", sha256="0" * 64, line_count=3,
                   content="def plan():\n    helper()\n")  # fmt: skip
    db.add_all([f, m.AssignmentSpec(repo_id=repo.id, filename="spec.md", content="Build it.")])
    db.flush()
    entry = m.Symbol(repo_id=repo.id, file_id=f.id, qualname="api.routes.plan",
                     kind=m.SymbolKind.function, start_line=1, end_line=2,
                     is_entry_point=True, entry_kind=m.EntryKind.route)  # fmt: skip
    helper = m.Symbol(repo_id=repo.id, file_id=f.id, qualname="api.routes.helper",
                      kind=m.SymbolKind.function, start_line=3, end_line=3)  # fmt: skip
    db.add_all([entry, helper])
    db.flush()
    feature = m.Feature(repo_id=repo.id, entry_symbol_id=entry.id)
    db.add_all([
        m.CallEdge(repo_id=repo.id, caller_id=entry.id, callee_id=helper.id,
                   callee_text="helper", resolved=True, call_line=2),
        m.CallEdge(repo_id=repo.id, caller_id=entry.id, callee_id=None,
                   callee_text="json.dumps", resolved=False, call_line=2),
        feature,
    ])  # fmt: skip
    db.flush()
    db.add(m.FeatureSymbol(feature_id=feature.id, symbol_id=entry.id, depth=0))
    q = m.Question(repo_id=repo.id, feature_id=feature.id, symbol_id=entry.id,
                   type=m.QuestionType.why, text="Why?", cite_file_id=f.id,
                   cite_start=1, cite_end=2, verified=True)  # fmt: skip
    session = m.ReviewSession(repo_id=repo.id, user_id=student.id, time_budget_min=20)
    db.add_all([q, session])
    db.flush()
    answer = m.Answer(session_id=session.id, question_id=q.id, text="Because.",
                      band=m.Band.weak, evidence_cite={"file_id": f.id, "path": f.path,
                                                       "start": 1, "end": 2})  # fmt: skip
    db.add(answer)
    db.flush()
    follow_up = m.Answer(session_id=session.id, question_id=q.id, parent_answer_id=answer.id,
                         text="More.")  # fmt: skip
    db.add_all([
        follow_up,
        m.ScoreFlag(answer_id=answer.id, reason="unfair", reviewer_id=prof.id),
        m.Mastery(user_id=student.id, feature_id=feature.id, band=m.Band.weak),
        m.AuditLog(actor_id=admin.id, action="role_changed", target_type="user",
                   target_id=student.id, detail_json={"to": "student"}),
        m.AuditLog(actor_id=None, action="model_error", target_type="repo",
                   target_id=repo.id, detail_json={"stage": "naming"}),
    ])  # fmt: skip
    db.flush()
    # A focused session paused on a follow-up to `answer`.
    session.feature_id = feature.id
    session.current_question_id = q.id
    session.current_parent_answer_id = answer.id
    db.commit()
    return {"admin": admin, "prof": prof, "student": student, "course": course, "repo": repo,
            "feature": feature, "question": q, "session": session, "answer": answer,
            "follow_up": follow_up}  # fmt: skip


REPO_DERIVED = [m.RepoFile, m.AssignmentSpec, m.Symbol, m.CallEdge, m.Feature, m.FeatureSymbol,
                m.Question, m.ReviewSession, m.Answer, m.ScoreFlag, m.Mastery]  # fmt: skip


def test_world_is_fully_populated(db):
    # Without this pragma SQLite ignores ON DELETE CASCADE and the tests below mean nothing.
    assert db.connection().exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
    make_world(db)
    for model in REPO_DERIVED:
        assert count(db, model) > 0, model.__tablename__


def test_deleting_a_repo_cascades_to_everything_derived_from_it(db):
    w = make_world(db)
    other = m.Repo(owner_id=w["student"].id, course_id=w["course"].id, name="untouched")
    db.add(other)
    db.commit()

    db.delete(w["repo"])
    db.commit()
    db.expire_all()

    for model in REPO_DERIVED:
        assert count(db, model) == 0, f"{model.__tablename__} rows survived the repo delete"
    # Only the deleted repo's rows go: the user, the course, enrollments, other repos and the
    # audit trail stay.
    assert count(db, m.Repo) == 1
    assert count(db, m.User) == 3
    assert count(db, m.Enrollment) == 2
    assert count(db, m.AuditLog) == 2


def test_deleting_a_user_cascades_to_their_data_and_keeps_the_audit_trail(db):
    w = make_world(db)
    student_id, admin_id, prof_id = w["student"].id, w["admin"].id, w["prof"].id

    db.delete(w["student"])
    db.commit()
    db.expire_all()

    assert count(db, m.Repo) == 0
    for model in REPO_DERIVED:
        assert count(db, model) == 0, model.__tablename__
    assert db.scalars(select(m.Enrollment.user_id)).all() == [prof_id]
    assert {u.id for u in db.scalars(select(m.User))} == {admin_id, prof_id}

    # Deleting the admin nulls the references that only *mention* them.
    db.delete(db.get(m.User, admin_id))
    db.commit()
    db.expire_all()
    assert db.scalar(select(m.Course.created_by)) is None
    assert db.scalars(select(m.AuditLog.actor_id)).all() == [None, None]
    assert student_id not in {u.id for u in db.scalars(select(m.User))}


def test_deleting_the_flag_reviewer_keeps_the_flag(db):
    w = make_world(db)
    db.delete(w["prof"])
    db.commit()
    db.expire_all()
    flag = db.scalars(select(m.ScoreFlag)).one()
    assert flag.reviewer_id is None


def test_course_with_repos_cannot_be_deleted(db):
    w = make_world(db)
    db.delete(w["course"])
    with pytest.raises(IntegrityError):
        db.commit()


def test_defaults_f5_f12_and_statuses(db):
    w = make_world(db)
    repo = db.get(m.Repo, w["repo"].id)
    assert repo.status is m.RepoStatus.queued
    assert repo.error is None and repo.file_count == 0 and repo.uploaded_at is not None
    assert all(s.is_pure is False for s in db.scalars(select(m.Symbol)))  # F12
    assert db.scalars(select(m.ReviewSession)).one().status is m.SessionStatus.active
    assert db.scalars(select(m.ScoreFlag)).one().status is m.FlagStatus.open
    user = db.get(m.User, w["student"].id)
    assert user.active is True and user.share_with_instructor is False

    # F5: repos.error round-trips as JSON.
    repo.error = {"fatal": None, "parse_errors": [{"path": "a.py", "message": "bad indent"}]}
    db.commit()
    db.expire_all()
    assert db.get(m.Repo, repo.id).error["parse_errors"][0]["path"] == "a.py"

    # F6: a follow-up answer with no band is "not scored".
    assert db.scalars(select(m.Answer).where(m.Answer.band.is_(None))).one().parent_answer_id


def test_enum_check_constraint_rejects_unknown_values(db):
    make_world(db)
    db.connection().exec_driver_sql("UPDATE answers SET band = 'strong' WHERE id = 1")
    with pytest.raises(IntegrityError):
        db.connection().exec_driver_sql("UPDATE answers SET band = 'excellent' WHERE id = 1")


def test_deleting_a_parent_answer_keeps_its_follow_up(db):
    # SET NULL, not CASCADE: answers already go with their session, and a chain of follow-ups
    # must not hit MySQL's cascade depth limit.
    w = make_world(db)
    db.delete(db.get(m.Answer, w["answer"].id))
    db.commit()
    db.expire_all()
    follow_up = db.get(m.Answer, w["follow_up"].id)
    assert follow_up is not None and follow_up.parent_answer_id is None
    assert db.get(m.ReviewSession, w["session"].id).current_parent_answer_id is None


def test_deleting_a_session_deletes_every_answer_in_it(db):
    w = make_world(db)
    db.delete(db.get(m.ReviewSession, w["session"].id))
    db.commit()
    db.expire_all()
    assert count(db, m.Answer) == 0
    assert count(db, m.ScoreFlag) == 0
    assert count(db, m.Question) == 1


def test_session_focus_and_resume_pointers(db):
    w = make_world(db)
    session = db.get(m.ReviewSession, w["session"].id)
    assert (session.feature_id, session.current_question_id, session.current_parent_answer_id) == (
        w["feature"].id, w["question"].id, w["answer"].id)  # fmt: skip
    # A new session defaults to a whole-repo review with nothing on screen.
    fresh = m.ReviewSession(repo_id=w["repo"].id, user_id=w["student"].id, time_budget_min=45)
    db.add(fresh)
    db.commit()
    db.expire_all()
    fresh = db.get(m.ReviewSession, fresh.id)
    assert fresh.feature_id is None and fresh.current_question_id is None
    assert fresh.current_parent_answer_id is None


def test_session_pointers_are_cleared_not_cascaded(db):
    w = make_world(db)
    # Regenerating questions for a repo deletes them; the session survives without a pointer.
    db.delete(db.get(m.Question, w["question"].id))
    db.commit()
    db.expire_all()
    session = db.get(m.ReviewSession, w["session"].id)
    assert session is not None and session.current_question_id is None
    assert session.current_parent_answer_id is None  # its answers went with the question

    db.delete(db.get(m.Feature, w["feature"].id))
    db.commit()
    db.expire_all()
    assert db.get(m.ReviewSession, w["session"].id).feature_id is None
