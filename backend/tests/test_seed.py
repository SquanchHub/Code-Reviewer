"""V-3: ``app.seed`` creates the §4.6 synthetic accounts, idempotently, from ``SEED_PASSWORD``."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import db as app_db
from app import models as m
from app import seed
from app.config import get_settings
from app.db import get_db
from app.main import app

# Test-only password, built at run time so nothing password-shaped is committed.
PASSWORD = "-".join(["seed", "test", "only", "value"])


def count(db, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


def user(db, username) -> m.User:
    return db.scalar(select(m.User).where(m.User.username == username))


def roster(db) -> dict[str, set[tuple[str, str]]]:
    """course code -> {(username, course_role)}"""
    rows = db.execute(
        select(m.Course.code, m.User.username, m.Enrollment.course_role)
        .join(m.Enrollment, m.Enrollment.course_id == m.Course.id)
        .join(m.User, m.User.id == m.Enrollment.user_id)
    ).all()
    out: dict[str, set[tuple[str, str]]] = {}
    for code, username, role in rows:
        out.setdefault(code, set()).add((username, role.value))
    return out


@pytest.fixture
def login(db):
    app.dependency_overrides[get_db] = lambda: db
    client = TestClient(app)

    def do(username, password=PASSWORD):
        return client.post("/api/auth/login", json={"username": username, "password": password})

    yield do
    app.dependency_overrides.pop(get_db, None)


# --- what gets created -----------------------------------------------------------------------


def test_creates_the_workplan_accounts(db):
    result = seed.seed(db, PASSWORD)
    assert (result.users, result.courses, result.enrollments) == (11, 2, 10)

    roles = {u.username: u.role for u in db.scalars(select(m.User))}
    assert roles == {
        "admin1": m.Role.admin, "prof1": m.Role.instructor, "prof2": m.Role.instructor,
        **{f"student{n}": m.Role.student for n in range(1, 9)},
    }  # fmt: skip
    courses = {(c.code, c.term) for c in db.scalars(select(m.Course))}
    assert courses == {("CS639", "Fall 2026"), ("CS540", "Fall 2026")}
    assert roster(db) == {
        "CS639": {("prof1", "instructor"), *((f"student{n}", "student") for n in range(1, 8))},
        "CS540": {("prof2", "instructor"), ("student8", "student")},
    }


def test_students_1_to_6_share_and_the_rest_do_not(db):
    seed.seed(db, PASSWORD)
    sharing = {u.username for u in db.scalars(select(m.User)) if u.share_with_instructor}
    assert sharing == {f"student{n}" for n in range(1, 7)}


def test_courses_are_created_by_the_admin_and_everyone_is_active(db):
    seed.seed(db, PASSWORD)
    admin = user(db, "admin1")
    assert {c.created_by for c in db.scalars(select(m.Course))} == {admin.id}
    assert all(u.active for u in db.scalars(select(m.User)))


def test_the_password_is_hashed_never_stored(db):
    seed.seed(db, PASSWORD)
    for u in db.scalars(select(m.User)):
        assert PASSWORD not in u.password_hash and u.password_hash.startswith("$2")


@pytest.mark.parametrize(
    ("username", "home_role"),
    [("admin1", "admin"), ("prof1", "instructor"), ("student1", "student")],
)
def test_seeded_accounts_can_sign_in(db, login, username, home_role):
    seed.seed(db, PASSWORD)
    r = login(username)
    assert r.status_code == 200, r.text
    assert r.json()["role"] == home_role
    assert login(username, PASSWORD + "x").status_code == 401


def test_prof1_sees_cs639_and_student8_sees_cs540(db, login):
    seed.seed(db, PASSWORD)
    assert [c["code"] for c in login("prof1").json()["courses"]] == ["CS639"]
    assert [(c["code"], c["course_role"]) for c in login("student8").json()["courses"]] == [
        ("CS540", "student")
    ]


# --- idempotent ------------------------------------------------------------------------------


def test_running_twice_creates_nothing_new(db):
    seed.seed(db, PASSWORD)
    before = (count(db, m.User), count(db, m.Course), count(db, m.Enrollment))
    result = seed.seed(db, PASSWORD)
    assert (result.users, result.courses, result.enrollments) == (0, 0, 0)
    assert (count(db, m.User), count(db, m.Course), count(db, m.Enrollment)) == before


def test_rerun_keeps_changes_made_since(db, login):
    seed.seed(db, PASSWORD)
    s7, s1 = user(db, "student7"), user(db, "student1")
    s7.active = False
    s1.share_with_instructor = False
    old_hash = s1.password_hash
    db.commit()

    seed.seed(db, PASSWORD + "-rotated")  # a different password doesn't reset anyone
    db.expire_all()
    assert user(db, "student7").active is False
    assert user(db, "student1").share_with_instructor is False
    assert user(db, "student1").password_hash == old_hash
    assert login("student1").status_code == 200


def test_fills_in_what_is_missing(db):
    db.add(m.User(username="prof1", password_hash="x", role=m.Role.instructor,
                  display_name="Existing"))  # fmt: skip
    db.commit()
    result = seed.seed(db, PASSWORD)
    assert result.users == 10  # everyone but prof1
    assert user(db, "prof1").display_name == "Existing"
    assert ("prof1", "instructor") in roster(db)["CS639"]  # still enrolled


# --- refuses a missing or weak password ------------------------------------------------------


@pytest.mark.parametrize(
    "password", ["", "short", "x" * (seed.MIN_PASSWORD_LEN - 1), "é" * 40]
)  # fmt: skip
def test_refuses_a_missing_short_or_overlong_password(db, password):
    with pytest.raises(seed.SeedError):
        seed.seed(db, password)
    assert count(db, m.User) == 0


# --- python -m app.seed ----------------------------------------------------------------------


@pytest.fixture
def run_main(db, monkeypatch):
    monkeypatch.setattr(app_db, "SessionLocal", lambda: Session(bind=db.get_bind()))

    def run(password: str):
        monkeypatch.setenv("SEED_PASSWORD", password)  # beats any local .env
        get_settings.cache_clear()
        try:
            return seed.main()
        finally:
            get_settings.cache_clear()

    return run


def test_main_seeds_from_the_environment(db, run_main, capsys):
    assert run_main(PASSWORD) == 0
    assert "created 11 users, 2 courses, 10 enrollments" in capsys.readouterr().out
    assert count(db, m.User) == 11


def test_main_without_seed_password_fails_and_writes_nothing(db, run_main, capsys):
    assert run_main("") == 1
    err = capsys.readouterr().err
    assert "SEED_PASSWORD is not set" in err
    assert count(db, m.User) == 0
