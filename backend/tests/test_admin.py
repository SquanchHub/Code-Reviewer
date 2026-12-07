"""V-7: admin routes (users, courses, enrollments, audit, status)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app import models as m
from app.auth import passwords
from app.models import Role

PASSWORD = "temp-pass-123"


@pytest.fixture
def seed(db):
    def user(name, role, active=True):
        u = m.User(username=name, password_hash="x", role=role, display_name=name.title(),
                   active=active)  # fmt: skip
        db.add(u)
        return u

    users = {
        "root": user("root", Role.admin),
        "s1": user("s1", Role.student),
        "prof": user("prof", Role.instructor),
    }
    db.flush()
    course = m.Course(code="CS639", term="F26", name="Course", created_by=users["root"].id)
    db.add(course)
    db.flush()
    db.add(m.Enrollment(course_id=course.id, user_id=users["s1"].id, course_role="student"))
    db.commit()
    return {**users, "course": course, "db": db}


def audit_actions(db) -> list[str]:
    db.expire_all()
    return [a.action for a in db.scalars(select(m.AuditLog).order_by(m.AuditLog.id))]


# --- role guard -------------------------------------------------------------------------------

ROUTES = [
    ("get", "/api/admin/users", None),
    (
        "post",
        "/api/admin/users",
        {"username": "x1x", "display_name": "x", "role": "student", "temporary_password": PASSWORD},
    ),  # fmt: skip
    ("patch", "/api/admin/users/1", {"active": False}),
    ("delete", "/api/admin/users/2", None),
    ("get", "/api/admin/courses", None),
    ("post", "/api/admin/courses", {"code": "CS1", "term": "F26", "name": "n"}),
    ("post", "/api/admin/courses/1/enrollments", {"user_id": 3, "course_role": "instructor"}),
    ("delete", "/api/admin/courses/1/enrollments/2", None),
    ("get", "/api/admin/audit", None),
    ("get", "/api/admin/status", None),
]


@pytest.mark.parametrize("who", ["s1", "prof"])
@pytest.mark.parametrize("method,path,body", ROUTES)
def test_admin_routes_are_admin_only(seed, client_as, who, method, path, body):
    kwargs = {"json": body} if body is not None else {}
    r = client_as(who).request(method.upper(), path, **kwargs)
    assert r.status_code == 403
    assert audit_actions(seed["db"]) == []


# --- users ------------------------------------------------------------------------------------


def test_list_users_with_courses_and_no_hash(seed, client_as):
    r = client_as("root").get("/api/admin/users")
    assert r.status_code == 200
    by_name = {u["username"]: u for u in r.json()}
    assert set(by_name) == {"root", "s1", "prof"}
    s1 = by_name["s1"]
    assert s1["role"] == "student" and s1["active"] is True and s1["course_count"] == 1
    assert s1["courses"] == [
        {"id": seed["course"].id, "code": "CS639", "term": "F26", "course_role": "student"}
    ]
    assert "password" not in r.text and "hash" not in r.text


def test_create_user_hashes_password_and_audits(seed, client_as):
    r = client_as("root").post("/api/admin/users", json={
        "username": "student7", "display_name": " Student Seven ", "role": "student",
        "temporary_password": PASSWORD,
    })  # fmt: skip
    assert r.status_code == 201, r.text
    assert r.json()["username"] == "student7" and r.json()["display_name"] == "Student Seven"
    assert PASSWORD not in r.text
    db = seed["db"]
    db.expire_all()
    user = db.scalar(select(m.User).where(m.User.username == "student7"))
    assert passwords.verify_password(PASSWORD, user.password_hash)
    [row] = db.scalars(select(m.AuditLog)).all()
    assert (row.action, row.actor_id, row.target_id) == ("user_created", seed["root"].id, user.id)
    assert row.detail_json == {"username": "student7", "role": "student"}
    assert PASSWORD not in str(row.detail_json)
    # The new account can sign in.
    from fastapi.testclient import TestClient

    from app.main import app

    login = TestClient(app).post("/api/auth/login",
                                 json={"username": "student7", "password": PASSWORD})  # fmt: skip
    assert login.status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"username": "Bad Name", "display_name": "x", "role": "student",
         "temporary_password": PASSWORD},
        {"username": "ab", "display_name": "x", "role": "student", "temporary_password": PASSWORD},
        {"username": "okname", "display_name": "x", "role": "student",
         "temporary_password": "short"},
        {"username": "okname", "display_name": "x", "role": "student",
         "temporary_password": "é" * 40},  # 80 bytes > bcrypt's 72
        {"username": "okname", "display_name": "   ", "role": "student",
         "temporary_password": PASSWORD},
        {"username": "okname", "display_name": "x", "role": "god", "temporary_password": PASSWORD},
    ],
)  # fmt: skip
def test_create_user_validation(seed, client_as, body):
    r = client_as("root").post("/api/admin/users", json=body)
    assert r.status_code == 422
    assert audit_actions(seed["db"]) == []


def test_create_user_duplicate_is_409(seed, client_as):
    r = client_as("root").post("/api/admin/users", json={
        "username": "prof", "display_name": "x", "role": "student", "temporary_password": PASSWORD,
    })  # fmt: skip
    assert r.status_code == 409 and r.json()["code"] == "username_taken"


def test_change_role_and_deactivate_audit(seed, client_as):
    root = client_as("root")
    uid = seed["prof"].id
    r = root.patch(f"/api/admin/users/{uid}", json={"role": "admin"})
    assert r.status_code == 200 and r.json()["role"] == "admin"
    r = root.patch(f"/api/admin/users/{seed['s1'].id}", json={"active": False})
    assert r.status_code == 200 and r.json()["active"] is False
    assert audit_actions(seed["db"]) == ["role_changed", "user_deactivated"]
    first = seed["db"].scalar(select(m.AuditLog).order_by(m.AuditLog.id))
    assert first.detail_json == {"username": "prof", "from_role": "instructor", "to_role": "admin"}


def test_deactivated_user_is_blocked_on_next_request(seed, client_as):
    student = client_as("s1")
    assert student.get("/api/me").status_code == 200
    client_as("root").patch(f"/api/admin/users/{seed['s1'].id}", json={"active": False})
    assert student.get("/api/me").status_code == 401
    client_as("root").patch(f"/api/admin/users/{seed['s1'].id}", json={"active": True})
    assert student.get("/api/me").status_code == 200
    assert audit_actions(seed["db"])[-1] == "user_reactivated"


def test_no_op_patch_writes_no_audit_and_empty_patch_is_422(seed, client_as):
    root = client_as("root")
    assert root.patch(f"/api/admin/users/{seed['s1'].id}", json={"active": True}).status_code == 200
    assert root.patch(f"/api/admin/users/{seed['s1'].id}", json={}).status_code == 422
    assert root.patch("/api/admin/users/9999", json={"active": False}).status_code == 404
    assert audit_actions(seed["db"]) == []


@pytest.mark.parametrize(
    "change", [{"role": "student"}, {"active": False}, {"role": "instructor", "active": False}]
)
def test_last_active_admin_cannot_be_demoted_or_deactivated(seed, client_as, change):
    r = client_as("root").patch(f"/api/admin/users/{seed['root'].id}", json=change)
    assert r.status_code == 409 and r.json()["code"] == "last_admin"
    seed["db"].expire_all()
    root = seed["db"].get(m.User, seed["root"].id)
    assert root.role == Role.admin and root.active
    assert audit_actions(seed["db"]) == []


def test_an_inactive_admin_does_not_count(seed, client_as):
    db = seed["db"]
    db.add(m.User(username="old", password_hash="x", role=Role.admin, display_name="o",
                  active=False))  # fmt: skip
    db.commit()
    r = client_as("root").patch(f"/api/admin/users/{seed['root'].id}", json={"role": "student"})
    assert r.status_code == 409


def test_admin_can_step_down_when_another_admin_exists(seed, client_as):
    root = client_as("root")
    root.patch(f"/api/admin/users/{seed['prof'].id}", json={"role": "admin"})
    r = root.patch(f"/api/admin/users/{seed['root'].id}", json={"role": "instructor"})
    assert r.status_code == 200
    assert client_as("root").get("/api/admin/users").status_code == 403  # no longer an admin


def test_delete_user_cascades_and_audits(seed, client_as):
    db = seed["db"]
    s1 = seed["s1"]
    repo = m.Repo(owner_id=s1.id, course_id=seed["course"].id, name="r", status="ready")
    db.add(repo)
    db.commit()
    r = client_as("root").delete(f"/api/admin/users/{s1.id}")
    assert r.status_code == 204
    db.expire_all()
    assert db.get(m.User, s1.id) is None
    assert db.scalar(select(m.Repo)) is None
    assert db.scalar(select(m.Enrollment)) is None
    [row] = db.scalars(select(m.AuditLog)).all()
    assert row.action == "user_deleted" and row.detail_json["username"] == "s1"


def test_delete_last_admin_is_409(seed, client_as):
    r = client_as("root").delete(f"/api/admin/users/{seed['root'].id}")
    assert r.status_code == 409 and r.json()["code"] == "last_admin"


def test_delete_user_with_busy_repo_is_409(seed, client_as):
    db = seed["db"]
    db.add(m.Repo(owner_id=seed["s1"].id, course_id=seed["course"].id, name="r",
                  status="parsing"))  # fmt: skip
    db.commit()
    r = client_as("root").delete(f"/api/admin/users/{seed['s1'].id}")
    assert r.status_code == 409 and r.json()["code"] == "user_busy"
    assert db.get(m.User, seed["s1"].id) is not None


# --- courses & enrollments --------------------------------------------------------------------


def test_courses_list_and_create(seed, client_as):
    root = client_as("root")
    [course] = root.get("/api/admin/courses").json()
    assert course == {"id": seed["course"].id, "code": "CS639", "term": "F26", "name": "Course",
                      "student_count": 1, "instructor_count": 0}  # fmt: skip
    r = root.post("/api/admin/courses", json={"code": "CS540", "term": "S27", "name": "AI"})
    assert r.status_code == 201 and r.json()["student_count"] == 0
    dup = root.post("/api/admin/courses", json={"code": "CS540", "term": "S27", "name": "AI"})
    assert dup.status_code == 409 and dup.json()["code"] == "course_exists"
    bad = root.post("/api/admin/courses", json={"code": "cs 540", "term": "S27", "name": "AI"})
    assert bad.status_code == 422
    assert audit_actions(seed["db"]) == ["course_created"]


def test_enroll_and_unenroll(seed, client_as):
    root = client_as("root")
    cid, pid = seed["course"].id, seed["prof"].id
    r = root.post(f"/api/admin/courses/{cid}/enrollments",
                  json={"user_id": pid, "course_role": "instructor"})  # fmt: skip
    assert r.status_code == 201
    again = root.post(f"/api/admin/courses/{cid}/enrollments",
                      json={"user_id": pid, "course_role": "instructor"})  # fmt: skip
    assert again.status_code == 409 and again.json()["code"] == "already_enrolled"
    assert root.delete(f"/api/admin/courses/{cid}/enrollments/{pid}").status_code == 204
    gone = root.delete(f"/api/admin/courses/{cid}/enrollments/{pid}")
    assert gone.status_code == 404 and gone.json()["code"] == "not_enrolled"
    assert audit_actions(seed["db"]) == ["enrollment_added", "enrollment_removed"]
    row = seed["db"].scalar(select(m.AuditLog).order_by(m.AuditLog.id))
    assert row.detail_json["course_code"] == "CS639" and row.detail_json["username"] == "prof"


def test_enroll_checks_role_and_existence(seed, client_as):
    root = client_as("root")
    cid = seed["course"].id
    r = root.post(f"/api/admin/courses/{cid}/enrollments",
                  json={"user_id": seed["prof"].id, "course_role": "student"})  # fmt: skip
    assert r.status_code == 422 and r.json()["code"] == "role_mismatch"
    r = root.post(f"/api/admin/courses/{cid}/enrollments",
                  json={"user_id": seed["root"].id, "course_role": "instructor"})  # fmt: skip
    assert r.status_code == 422
    assert root.post("/api/admin/courses/999/enrollments",
                     json={"user_id": seed["s1"].id, "course_role": "student"}
                     ).status_code == 404  # fmt: skip
    missing_user = {"user_id": 999, "course_role": "student"}
    assert root.post(f"/api/admin/courses/{cid}/enrollments", json=missing_user).status_code == 404


def test_acceptance_flow_admin_sets_up_a_course(seed, client_as):
    """Spec acceptance "Admin console": create course, student, instructor; enroll both."""
    root = client_as("root")
    cid = root.post("/api/admin/courses", json={"code": "CS700", "term": "F26",
                                                "name": "N"}).json()["id"]  # fmt: skip
    sid = root.post("/api/admin/users", json={"username": "stud9", "display_name": "S",
                    "role": "student", "temporary_password": PASSWORD}).json()["id"]  # fmt: skip
    iid = root.post("/api/admin/users", json={"username": "inst9", "display_name": "I",
                    "role": "instructor", "temporary_password": PASSWORD}).json()["id"]  # fmt: skip
    for uid, role in [(sid, "student"), (iid, "instructor")]:
        assert root.post(f"/api/admin/courses/{cid}/enrollments",
                         json={"user_id": uid, "course_role": role}).status_code == 201  # fmt: skip
    me = client_as("stud9").get("/api/me").json()
    assert [c["code"] for c in me["courses"]] == ["CS700"]
    assert audit_actions(seed["db"]) == [
        "course_created", "user_created", "user_created", "enrollment_added", "enrollment_added",
    ]  # fmt: skip


# --- audit & status ---------------------------------------------------------------------------


def test_audit_filters(seed, client_as):
    db = seed["db"]
    now = datetime.now(UTC).replace(tzinfo=None)
    db.add_all([
        m.AuditLog(actor_id=seed["root"].id, action="user_created", target_type="user",
                   target_id=1, detail_json={"username": "a"}, at=now - timedelta(days=3)),
        m.AuditLog(actor_id=seed["prof"].id, action="band_changed", target_type="flag",
                   target_id=2, detail_json={}, at=now),
        m.AuditLog(actor_id=None, action="model_error", target_type="repo", target_id=3,
                   detail_json={}, at=now),
    ])  # fmt: skip
    db.commit()
    root = client_as("root")
    all_rows = root.get("/api/admin/audit").json()
    assert [r["action"] for r in all_rows][-1] == "user_created"  # newest first
    system = [r for r in all_rows if r["action"] == "model_error"][0]
    assert system["actor"] is None
    by_actor = root.get("/api/admin/audit", params={"actor_id": seed["prof"].id}).json()
    assert [r["action"] for r in by_actor] == ["band_changed"]
    assert by_actor[0]["actor"]["username"] == "prof"
    by_action = root.get("/api/admin/audit", params={"action": "model_error"}).json()
    assert len(by_action) == 1
    today = now.date().isoformat()
    recent = root.get("/api/admin/audit", params={"since": today}).json()
    assert {r["action"] for r in recent} == {"band_changed", "model_error"}
    two_days_ago = (now - timedelta(days=2)).date().isoformat()
    old = root.get("/api/admin/audit", params={"until": two_days_ago}).json()
    assert [r["action"] for r in old] == ["user_created"]
    assert root.get("/api/admin/audit", params={"since": "yesterday"}).status_code == 422


def test_status_counts(seed, client_as):
    db = seed["db"]
    now = datetime.now(UTC).replace(tzinfo=None)
    cid, sid = seed["course"].id, seed["s1"].id

    def repo(status, at=now):
        db.add(m.Repo(owner_id=sid, course_id=cid, name="r", status=status, uploaded_at=at))

    repo("queued")
    repo("queued")
    repo("failed")
    repo("failed", now - timedelta(days=2))
    repo("ready")
    db.add_all([
        m.AuditLog(actor_id=None, action="model_error", target_type="repo", at=now),
        m.AuditLog(actor_id=None, action="model_timeout", target_type="repo", at=now),
        m.AuditLog(actor_id=None, action="model_timeout", target_type="repo",
                   at=now - timedelta(days=2)),
    ])  # fmt: skip
    db.commit()
    assert client_as("root").get("/api/admin/status").json() == {
        "queue_depth": 2, "failed_uploads_24h": 1, "model_errors_24h": 1, "model_timeouts_24h": 1,
    }  # fmt: skip


def test_admin_cannot_read_student_work(seed, client_as):
    db = seed["db"]
    repo = m.Repo(owner_id=seed["s1"].id, course_id=seed["course"].id, name="r", status="ready")
    db.add(repo)
    db.commit()
    root = client_as("root")
    assert root.get(f"/api/repos/{repo.id}").status_code == 404
    assert root.get(f"/api/repos/{repo.id}/report").status_code == 404


def test_audit_hides_reasons_and_marks_deleted_actors(seed, client_as):
    db = seed["db"]
    db.add_all([
        m.AuditLog(actor_id=None, action="band_changed", target_type="flag", target_id=1,
                   detail_json={"decision": "upheld", "reason": "the student wrote: secret"}),
        m.AuditLog(actor_id=None, action="model_timeout", target_type="repo", detail_json={}),
    ])  # fmt: skip
    db.commit()
    rows = {r["action"]: r for r in client_as("root").get("/api/admin/audit").json()}
    assert rows["band_changed"]["detail"] == {"decision": "upheld"}
    assert "secret" not in str(rows)
    assert rows["band_changed"]["actor"] == {"id": None, "username": None}  # deleted user
    assert rows["model_timeout"]["actor"] is None  # the system


def test_role_change_refused_while_enrolled(seed, client_as):
    r = client_as("root").patch(f"/api/admin/users/{seed['s1'].id}", json={"role": "instructor"})
    assert r.status_code == 409 and r.json()["code"] == "enrolled"
    assert audit_actions(seed["db"]) == []
