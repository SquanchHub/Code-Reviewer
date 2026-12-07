"""V-2: sign-in, the session cookie, GET/PATCH /me and the auth dependencies (workplan §4.2).

Spec "Roles and access control": every request carries a signed httpOnly JWT cookie;
``current_user`` rejects deactivated accounts; ``require_role`` answers 403; repo-, session- and
answer-scoped routes answer 404 (not 403) when the row isn't the caller's. Errors are
``{"detail", "code"}``.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import jwt as pyjwt
import pytest
from auth_helpers import cookie_header
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app import models as m
from app.auth import deps, passwords
from app.auth import jwt as auth_jwt
from app.auth.errors import install_error_handler
from app.config import get_settings
from app.db import get_db
from app.main import app

# Test-only passwords, built at run time so nothing password-shaped is committed.
GOOD = "-".join(["correct", "horse", "battery"])
BAD = "-".join(["wrong", "horse"])


def make_user(db, username, role=m.Role.student, *, password=GOOD, active=True, share=False):
    user = m.User(
        username=username,
        password_hash=passwords.hash_password(password),
        role=role,
        display_name=username.title(),
        active=active,
        share_with_instructor=share,
    )
    db.add(user)
    db.flush()
    return user


@pytest.fixture
def world(db):
    s1 = make_user(db, "student1", share=True)
    s2 = make_user(db, "student2")
    prof = make_user(db, "prof1", m.Role.instructor)
    admin = make_user(db, "admin1", m.Role.admin)
    gone = make_user(db, "student9", active=False)
    cs639 = m.Course(code="CS639", term="Fall 2026", name="AI Coding")
    cs540 = m.Course(code="CS540", term="Fall 2026", name="Intro AI")
    db.add_all([cs639, cs540])
    db.flush()
    db.add_all([
        m.Enrollment(course_id=cs639.id, user_id=s1.id, course_role=m.CourseRole.student),
        m.Enrollment(course_id=cs540.id, user_id=s1.id, course_role=m.CourseRole.student),
        m.Enrollment(course_id=cs639.id, user_id=prof.id, course_role=m.CourseRole.instructor),
    ])  # fmt: skip
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield SimpleNamespace(
        db=db, s1=s1, s2=s2, prof=prof, admin=admin, gone=gone, cs639=cs639, cs540=cs540,
        client=TestClient(app),
    )  # fmt: skip
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def settings_env(monkeypatch):
    """Change settings for one test; the cached settings are rebuilt before and after."""

    def set_env(**values):
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()

    yield set_env
    monkeypatch.undo()
    get_settings.cache_clear()


def login(client, username, password=GOOD):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def cookie_attrs(response) -> str:
    headers = [h for h in response.headers.get_list("set-cookie") if h.startswith("viva_session=")]
    assert len(headers) == 1, response.headers.get_list("set-cookie")
    return headers[0].lower()


def token_for(user_id, *, secret=None, exp_delta=timedelta(hours=1), alg="HS256", **extra):
    now = datetime.now(UTC)
    claims = {"sub": str(user_id), "iat": now, "exp": now + exp_delta, **extra}
    return pyjwt.encode(claims, secret or get_settings().JWT_SECRET, algorithm=alg)


def me_with(client, token):
    return client.get("/api/me", headers={"Cookie": f"viva_session={token}"})


# --- passwords -------------------------------------------------------------------------------


def test_password_hash_round_trip():
    hashed = passwords.hash_password(GOOD)
    assert hashed.startswith("$2") and GOOD not in hashed
    assert passwords.verify_password(GOOD, hashed)
    assert not passwords.verify_password(BAD, hashed)


def test_verify_password_never_raises_on_odd_input():
    hashed = passwords.hash_password(GOOD)
    assert not passwords.verify_password("x" * 200, hashed)  # bcrypt refuses > 72 bytes
    assert not passwords.verify_password(GOOD, "not-a-bcrypt-hash")
    assert not passwords.verify_password("", hashed)


def test_hash_password_refuses_what_bcrypt_would_truncate():
    with pytest.raises(ValueError):
        passwords.hash_password("é" * 40)  # 80 bytes in UTF-8
    with pytest.raises(ValueError):
        passwords.hash_password("")


# --- tokens ----------------------------------------------------------------------------------


def test_token_round_trip_and_lifetime():
    token = auth_jwt.issue_token(42)
    claims = pyjwt.decode(token, get_settings().JWT_SECRET, algorithms=["HS256"])
    assert claims["sub"] == "42"
    assert claims["exp"] - claims["iat"] == 8 * 3600
    assert auth_jwt.decode_token(token) == 42


@pytest.mark.parametrize(
    "token",
    [
        "",
        "not.a.jwt",
        "a.b.c",
    ],
)
def test_decode_rejects_garbage(token):
    assert auth_jwt.decode_token(token) is None


def test_decode_rejects_expired_forged_and_unsigned_tokens():
    assert auth_jwt.decode_token(token_for(1, exp_delta=timedelta(seconds=-1))) is None
    assert auth_jwt.decode_token(token_for(1, secret="x" * 48)) is None
    unsigned = pyjwt.encode({"sub": "1", "iat": 0, "exp": 2**40}, key=None, algorithm="none")
    assert auth_jwt.decode_token(unsigned) is None
    assert auth_jwt.decode_token(token_for("abc")) is None  # sub must be a user id
    now = datetime.now(UTC)
    no_exp = pyjwt.encode({"sub": "1", "iat": now}, get_settings().JWT_SECRET, algorithm="HS256")
    assert auth_jwt.decode_token(no_exp) is None


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_no_tokens_without_a_strong_secret(settings_env, secret):
    settings_env(JWT_SECRET=secret)
    with pytest.raises(auth_jwt.AuthNotConfigured):
        auth_jwt.issue_token(1)
    with pytest.raises(auth_jwt.AuthNotConfigured):
        auth_jwt.decode_token("a.b.c")


# --- POST /auth/login ------------------------------------------------------------------------


def test_login_sets_httponly_session_cookie_and_returns_me(world):
    r = login(world.client, "student1")
    assert r.status_code == 200, r.text
    assert r.json()["username"] == "student1"
    assert r.json()["role"] == "student"
    attrs = cookie_attrs(r)
    assert "httponly" in attrs
    assert "samesite=lax" in attrs
    assert "max-age=28800" in attrs
    assert "path=/" in attrs
    assert "secure" not in attrs.replace("httponly", "")  # COOKIE_SECURE defaults to false
    # The client keeps the cookie, so the next request is signed in.
    assert world.client.get("/api/me").json()["id"] == world.s1.id


def test_login_cookie_is_secure_when_configured(world, settings_env):
    settings_env(COOKIE_SECURE="true")
    assert "; secure" in cookie_attrs(login(world.client, "student1"))


@pytest.mark.parametrize(
    ("username", "password"),
    [("student1", BAD), ("nobody", GOOD), ("student9", GOOD), ("STUDENT1", GOOD)],
    ids=["wrong-password", "unknown-user", "deactivated", "case-sensitive"],
)
def test_login_failures_look_the_same(world, username, password):
    r = login(world.client, username, password)
    assert r.status_code == 401
    assert r.json() == {"detail": "Wrong username or password.", "code": "invalid_credentials"}
    assert not [h for h in r.headers.get_list("set-cookie") if h.startswith("viva_session=")]


def test_login_with_an_overlong_password_is_just_wrong(world):
    assert login(world.client, "student1", "x" * 100).status_code == 401


@pytest.mark.parametrize(
    "body",
    [{}, {"username": "student1"}, {"username": "student1", "password": GOOD, "role": "admin"},
     {"username": "", "password": GOOD}, {"username": "student1", "password": "x" * 1025}],
)  # fmt: skip
def test_login_validates_its_body(world, body):
    assert world.client.post("/api/auth/login", json=body).status_code == 422


def test_login_refuses_when_jwt_secret_is_missing(world, settings_env):
    settings_env(JWT_SECRET="")
    r = login(world.client, "student1")
    assert r.status_code == 503
    assert r.json()["code"] == "auth_not_configured"
    assert not r.headers.get_list("set-cookie")


# --- POST /auth/logout -----------------------------------------------------------------------


def test_logout_clears_the_cookie(world):
    login(world.client, "student1")
    r = world.client.post("/api/auth/logout")
    assert r.status_code == 204
    attrs = cookie_attrs(r)
    assert "max-age=0" in attrs and "httponly" in attrs
    assert world.client.get("/api/me").status_code == 401


def test_logout_needs_a_session(world):
    r = world.client.post("/api/auth/logout")
    assert r.status_code == 401
    assert r.json()["code"] == "not_signed_in"


# --- current_user (through GET /me) ----------------------------------------------------------


def test_me_without_cookie_is_401(world):
    r = world.client.get("/api/me")
    assert r.status_code == 401
    assert r.json() == {"detail": "Please sign in.", "code": "not_signed_in"}


def test_me_rejects_bad_tokens(world):
    assert me_with(world.client, "garbage").status_code == 401
    assert me_with(world.client, token_for(world.s1.id, secret="y" * 48)).status_code == 401
    expired = token_for(world.s1.id, exp_delta=timedelta(minutes=-1))
    assert me_with(world.client, expired).status_code == 401
    assert me_with(world.client, token_for(999_999)).status_code == 401  # no such user


def test_deactivation_ends_an_existing_session(world):
    client = TestClient(app, headers=cookie_header(world.s1))
    assert client.get("/api/me").status_code == 200
    world.s1.active = False
    world.db.commit()
    assert client.get("/api/me").status_code == 401


def test_deleted_user_session_is_401(world):
    headers = cookie_header(world.s2)
    world.db.delete(world.s2)
    world.db.commit()
    assert world.client.get("/api/me", headers=headers).status_code == 401


def test_me_shape(world):
    r = world.client.get("/api/me", headers=cookie_header(world.s1))
    assert r.status_code == 200
    assert r.json() == {
        "id": world.s1.id,
        "username": "student1",
        "role": "student",
        "display_name": "Student1",
        "share_with_instructor": True,
        "courses": [
            {"id": world.cs540.id, "code": "CS540", "term": "Fall 2026", "name": "Intro AI",
             "course_role": "student"},
            {"id": world.cs639.id, "code": "CS639", "term": "Fall 2026", "name": "AI Coding",
             "course_role": "student"},
        ],
    }  # fmt: skip


def test_me_for_instructor_and_admin(world):
    prof = world.client.get("/api/me", headers=cookie_header(world.prof)).json()
    assert prof["role"] == "instructor"
    assert [(c["code"], c["course_role"]) for c in prof["courses"]] == [("CS639", "instructor")]
    admin = world.client.get("/api/me", headers=cookie_header(world.admin)).json()
    assert admin["role"] == "admin" and admin["courses"] == []


def test_me_never_returns_the_password_hash(world):
    body = world.client.get("/api/me", headers=cookie_header(world.s1)).text
    assert "password" not in body and "$2" not in body


# --- PATCH /me/sharing -----------------------------------------------------------------------


def test_student_can_opt_in_and_out(world):
    headers = cookie_header(world.s2)
    r = world.client.patch("/api/me/sharing", headers=headers, json={"share_with_instructor": True})
    assert r.status_code == 200, r.text
    assert r.json()["share_with_instructor"] is True
    world.db.refresh(world.s2)
    assert world.s2.share_with_instructor is True
    r = world.client.patch(
        "/api/me/sharing", headers=headers, json={"share_with_instructor": False}
    )
    assert r.json()["share_with_instructor"] is False


@pytest.mark.parametrize("who", ["prof", "admin"])
def test_sharing_is_student_only(world, who):
    r = world.client.patch(
        "/api/me/sharing",
        headers=cookie_header(getattr(world, who)),
        json={"share_with_instructor": True},
    )
    assert r.status_code == 403
    assert r.json()["code"] == "forbidden"


@pytest.mark.parametrize(
    "body", [{}, {"share_with_instructor": "yes"}, {"share_with_instructor": 1},
             {"share_with_instructor": True, "role": "admin"}],
)  # fmt: skip
def test_sharing_validates_its_body(world, body):
    r = world.client.patch("/api/me/sharing", headers=cookie_header(world.s1), json=body)
    assert r.status_code == 422


def test_sharing_needs_a_session(world):
    r = world.client.patch("/api/me/sharing", json={"share_with_instructor": True})
    assert r.status_code == 401


# --- require_role and get_owned_* (a small app using the dependencies) -----------------------


@pytest.fixture
def owned(world):
    db = world.db
    repo = m.Repo(owner_id=world.s1.id, course_id=world.cs639.id, name="p3")
    db.add(repo)
    db.flush()
    f = m.RepoFile(repo_id=repo.id, path="a.py", sha256="0" * 64, line_count=1, content="x\n")
    db.add(f)
    db.flush()
    sym = m.Symbol(repo_id=repo.id, file_id=f.id, qualname="a.f", kind=m.SymbolKind.function,
                   start_line=1, end_line=1)  # fmt: skip
    db.add(sym)
    db.flush()
    feat = m.Feature(repo_id=repo.id, entry_symbol_id=sym.id)
    db.add(feat)
    db.flush()
    q = m.Question(repo_id=repo.id, feature_id=feat.id, symbol_id=sym.id,
                   type=m.QuestionType.why, text="Why?", cite_file_id=f.id, cite_start=1,
                   cite_end=1, verified=True)  # fmt: skip
    db.add(q)
    db.flush()
    sess = m.ReviewSession(repo_id=repo.id, user_id=world.s1.id, time_budget_min=20)
    db.add(sess)
    db.flush()
    ans = m.Answer(session_id=sess.id, question_id=q.id, text="Because.")
    db.add(ans)
    db.commit()

    small = FastAPI()
    install_error_handler(small)
    small.dependency_overrides[get_db] = lambda: db

    @small.get("/repos/{repo_id}")
    def _repo(repo: m.Repo = Depends(deps.get_owned_repo)):
        return {"id": repo.id}

    @small.get("/sessions/{sid}")
    def _session(s: m.ReviewSession = Depends(deps.get_owned_session)):
        return {"id": s.id}

    @small.get("/answers/{aid}")
    def _answer(a: m.Answer = Depends(deps.get_owned_answer)):
        return {"id": a.id}

    @small.get("/instructor-only")
    def _instr(u: m.User = Depends(deps.require_role("instructor"))):
        return {"id": u.id}

    @small.get("/staff")
    def _staff(u: m.User = Depends(deps.require_role("instructor", "admin"))):
        return {"id": u.id}

    return SimpleNamespace(client=TestClient(small), repo=repo, sess=sess, ans=ans)


def test_owner_reaches_own_rows(world, owned):
    h = cookie_header(world.s1)
    assert owned.client.get(f"/repos/{owned.repo.id}", headers=h).json() == {"id": owned.repo.id}
    assert owned.client.get(f"/sessions/{owned.sess.id}", headers=h).status_code == 200
    assert owned.client.get(f"/answers/{owned.ans.id}", headers=h).status_code == 200


@pytest.mark.parametrize("who", ["s2", "prof", "admin"])
def test_everyone_else_gets_404_not_403(world, owned, who):
    h = cookie_header(getattr(world, who))
    paths = (f"/repos/{owned.repo.id}", f"/sessions/{owned.sess.id}", f"/answers/{owned.ans.id}")
    for path in paths:
        r = owned.client.get(path, headers=h)
        assert r.status_code == 404, path
        assert r.json() == {"detail": "Not found.", "code": "not_found"}


def test_missing_rows_are_404_and_anonymous_is_401(world, owned):
    h = cookie_header(world.s1)
    for path in ("/repos/999", "/sessions/999", "/answers/999"):
        assert owned.client.get(path, headers=h).status_code == 404
    assert owned.client.get(f"/repos/{owned.repo.id}").status_code == 401


def test_require_role(world, owned):
    r = owned.client.get("/instructor-only", headers=cookie_header(world.prof))
    assert r.status_code == 200
    for who in (world.s1, world.admin):
        r = owned.client.get("/instructor-only", headers=cookie_header(who))
        assert r.status_code == 403
        assert r.json()["code"] == "forbidden"
    assert owned.client.get("/staff", headers=cookie_header(world.admin)).status_code == 200
    assert owned.client.get("/instructor-only").status_code == 401


def test_require_role_rejects_unknown_roles():
    with pytest.raises(ValueError):
        deps.require_role("teacher")
    with pytest.raises(ValueError):
        deps.require_role()


def test_role_changes_apply_to_existing_sessions(world, owned):
    h = cookie_header(world.s1)
    assert owned.client.get("/instructor-only", headers=h).status_code == 403
    world.s1.role = m.Role.instructor
    world.db.commit()
    assert owned.client.get("/instructor-only", headers=h).status_code == 200


# --- client_as (conftest) --------------------------------------------------------------------


def test_client_as_signs_in(world, client_as):
    assert client_as("prof1").get("/api/me").json()["username"] == "prof1"
