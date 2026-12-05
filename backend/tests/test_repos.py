"""B-3: POST /repos, GET /repos, GET /repos/{id} (spec: API; workplan §4.4, F9, F16).

Auth and mastery come from TEST-ONLY fallbacks (tests/fallbacks.py) until V-2 and V-4 land: the
caller is named by an ``X-Test-User`` header, and ``app.mastery`` has no ``band_counts`` yet, so
band counts are zeros. The security fixture is built at test time (F10)."""

import importlib
import importlib.util
import io
import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import fallbacks
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import models as m
from app.db import get_db
from app.ingest.storage import upload_path
from app.worker import run_once

fallbacks.install()  # TEST-ONLY: see tests/fallbacks.py
repos = importlib.import_module("app.routers.repos")

MB = 1024 * 1024
FIXTURE_BUILD = Path(__file__).resolve().parents[2] / "fixtures" / "security_repo" / "build.py"


def zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, text in files.items():
            zf.writestr(path, text)
    return buf.getvalue()


SMALL_ZIP = zip_bytes({"p3/app.py": "def main():\n    return 1\n", "p3/README.md": "hi\n"})


@pytest.fixture
def world(db, tmp_path, monkeypatch):
    def user(name, role=m.Role.student):
        u = m.User(username=name, password_hash="x", role=role, display_name=name)
        db.add(u)
        return u

    s1, s2, prof = user("s1"), user("s2"), user("prof1", m.Role.instructor)
    cs639 = m.Course(code="CS639", term="Fall 2026", name="Course")
    cs540 = m.Course(code="CS540", term="Fall 2026", name="Other")
    db.add_all([cs639, cs540])
    db.flush()
    for u, role in ((s1, m.CourseRole.student), (s2, m.CourseRole.student),
                    (prof, m.CourseRole.instructor)):  # fmt: skip
        db.add(m.Enrollment(course_id=cs639.id, user_id=u.id, course_role=role))
    db.commit()

    uploads = tmp_path / "uploads"
    monkeypatch.setattr(repos, "get_settings", lambda: SimpleNamespace(UPLOAD_DIR=str(uploads)))
    app = FastAPI()
    app.include_router(repos.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db

    return SimpleNamespace(
        db=db, s1=s1, s2=s2, prof=prof, cs639=cs639, cs540=cs540, uploads=uploads,
        client=TestClient(app),
    )  # fmt: skip


def as_(user) -> dict[str, str]:
    return {"X-Test-User": user.username}  # TEST-ONLY fallback auth header


def upload(w, data=SMALL_ZIP, *, user=None, course=None, filename="p3-planner.zip"):
    return w.client.post(
        "/api/repos",
        headers=as_(user or w.s1),
        data={"course_id": str((course or w.cs639).id)},
        files={"file": (filename, data, "application/zip")},
    )


def repo_count(db) -> int:
    return db.scalar(select(func.count(m.Repo.id)))


def leftover_files(w) -> list[str]:
    return sorted(os.listdir(w.uploads)) if w.uploads.exists() else []


# --- POST /repos -----------------------------------------------------------------------------


def test_upload_queues_the_repo_and_stores_the_zip(world):
    r = upload(world)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body == {"id": body["id"], "status": "queued"}
    repo = world.db.get(m.Repo, body["id"])
    assert (repo.owner_id, repo.course_id) == (world.s1.id, world.cs639.id)
    assert repo.status == m.RepoStatus.queued and repo.name == "p3-planner"
    assert upload_path(repo.id, world.uploads).read_bytes() == SMALL_ZIP
    assert leftover_files(world) == [f"{repo.id}.zip"]  # no temporary file left behind


def test_uploaded_security_fixture_is_scrubbed_by_the_worker(world, tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("security_fixture_build", FIXTURE_BUILD)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    info = build.build_zip(tmp_path / "fixture.zip", tmp_path / "repo")
    monkeypatch.setattr("app.ai.pipeline.run_model_stages", lambda db, rid: None)

    r = upload(world, Path(info["zip"]).read_bytes())
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    assert run_once(world.db, world.uploads) is True  # the worker finds the zip where B-3 put it

    r = world.client.get(f"/api/repos/{rid}", headers=as_(world.s1))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["error"] == {"fatal": None, "parse_errors": []}
    counts = {row["path"]: row["redaction_count"] for row in body["scrub"]}
    for path in info["secret_files"]:  # .env, the AWS-style key, the comment token
        assert counts.get(path, 0) >= 1, path
    for name, value in info["planted"].items():
        assert value not in r.text, name  # counts only, never the secrets
    assert leftover_files(world) == []


def test_zip_over_20_mb_refused_from_content_length(world):
    r = upload(world, os.urandom(21 * MB))
    assert r.status_code == 413
    assert r.json()["code"] == "zip_too_large" and "20 MB" in r.json()["detail"]
    assert repo_count(world.db) == 0 and leftover_files(world) == []


def test_size_also_checked_while_copying(world, monkeypatch):
    # A body without a trustworthy Content-Length is still cut off at the limit.
    monkeypatch.setattr(repos, "MAX_ZIP_BYTES", 1000)
    r = upload(world, os.urandom(5000))
    assert r.status_code == 413 and r.json()["code"] == "zip_too_large"
    assert repo_count(world.db) == 0 and leftover_files(world) == []


def test_2001_files_refused_with_a_clear_message(world):
    r = upload(world, zip_bytes({f"r/f{i}.py": "" for i in range(2001)}))
    assert r.status_code == 400
    assert r.json()["code"] == "too_many_files" and "2,000 files" in r.json()["detail"]
    assert repo_count(world.db) == 0 and leftover_files(world) == []


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (zip_bytes({"../evil.py": "x"}), "unsafe_path"),
        (b"this is not a zip", "bad_zip"),
        (zip_bytes({f"d{i}/": "" for i in range(10_001)}), "too_many_entries"),
    ],
)
def test_bad_zips_refused_before_queueing(world, data, code):
    r = upload(world, data)
    assert r.status_code == 400 and r.json()["code"] == code
    assert r.json()["detail"]
    assert repo_count(world.db) == 0 and leftover_files(world) == []


def test_upload_to_a_course_not_enrolled_in(world):
    r = upload(world, course=world.cs540)
    assert r.status_code == 403 and r.json()["code"] == "not_enrolled"
    r = upload(world, course=SimpleNamespace(id=999))
    assert r.status_code == 403 and r.json()["code"] == "not_enrolled"
    assert repo_count(world.db) == 0 and leftover_files(world) == []


def test_instructors_cannot_upload_or_list(world):
    r = upload(world, user=world.prof)  # enrolled in CS639, but as instructor
    assert r.status_code == 403 and r.json()["code"] == "students_only"
    r = world.client.get("/api/repos", headers=as_(world.prof))
    assert r.status_code == 403 and r.json()["code"] == "students_only"


def test_signed_out_gets_401(world):
    assert world.client.get("/api/repos").status_code == 401
    r = world.client.post("/api/repos", data={"course_id": str(world.cs639.id)},
                          files={"file": ("a.zip", SMALL_ZIP)})  # fmt: skip
    assert r.status_code == 401
    assert repo_count(world.db) == 0


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("p3-planner.zip", "p3-planner"),
        ("C:\\Users\\me\\proj.ZIP", "proj"),
        ("../../etc/x.zip", "x"),
        ("bad\x00\nname.zip", "badname"),
        ("", "repo"),
        (".zip", "repo"),
        (None, "repo"),
        ("a" * 400 + ".zip", "a" * 255),
    ],
)
def test_repo_name_from_file_name(filename, expected):
    assert repos.repo_name(filename) == expected


# --- GET /repos ------------------------------------------------------------------------------


def test_list_shows_only_my_repos_newest_first(world):
    first = upload(world, filename="one.zip").json()["id"]
    second = upload(world, filename="two.zip").json()["id"]
    upload(world, user=world.s2, filename="theirs.zip")
    entry = world.db.get(m.Repo, first)
    sym = m.Symbol(repo_id=first, file_id=_file(world.db, first).id, qualname="a.main",
                   kind=m.SymbolKind.function, start_line=1, end_line=2)  # fmt: skip
    world.db.add(sym)
    world.db.flush()
    world.db.add(m.Feature(repo_id=first, entry_symbol_id=sym.id))
    world.db.add(m.ReviewSession(repo_id=first, user_id=world.s1.id, time_budget_min=20))
    entry.file_count = 1
    world.db.commit()

    r = world.client.get("/api/repos", headers=as_(world.s1))
    assert r.status_code == 200, r.text
    rows = r.json()
    assert [row["id"] for row in rows] == [second, first]
    row = rows[1]
    assert row["uploaded_at"].endswith("Z")
    del row["uploaded_at"]
    assert row == {
        "id": first,
        "name": "one",
        "course": {"id": world.cs639.id, "code": "CS639", "term": "Fall 2026"},
        "status": "queued",
        "file_count": 1,
        "feature_count": 1,
        "session_count": 1,
        "band_counts": {"strong": 0, "partial": 0, "weak": 0, "not_yet": 0},
    }
    assert rows[0]["feature_count"] == 0 and rows[0]["session_count"] == 0


def test_band_counts_come_from_mastery_once_it_exists(world, monkeypatch):
    rid = upload(world).json()["id"]
    calls = []

    def band_counts(db, user_id, repo_id):
        calls.append((user_id, repo_id))
        return {"strong": 2, "weak": 1}

    monkeypatch.setattr(sys.modules["app.mastery"], "band_counts", band_counts, raising=False)
    row = world.client.get("/api/repos", headers=as_(world.s1)).json()[0]
    assert row["band_counts"] == {"strong": 2, "partial": 0, "weak": 1, "not_yet": 0}
    assert calls == [(world.s1.id, rid)]


def test_list_is_empty_for_a_new_student(world):
    r = world.client.get("/api/repos", headers=as_(world.s2))
    assert r.status_code == 200 and r.json() == []


# --- GET /repos/{id} -------------------------------------------------------------------------


def _file(db, repo_id, path="a.py", redactions=0):
    f = m.RepoFile(repo_id=repo_id, path=path, sha256="0" * 64, line_count=1, content="x\n",
                   redaction_count=redactions)  # fmt: skip
    db.add(f)
    db.flush()
    return f


def test_detail_shape_and_scrub_report(world):
    rid = upload(world).json()["id"]
    for path, n in (("b.py", 0), ("a.env", 1), ("config/keys.py", 3)):
        _file(world.db, rid, path, n)
    repo = world.db.get(m.Repo, rid)
    repo.status, repo.file_count = m.RepoStatus.ready, 3
    world.db.commit()

    r = world.client.get(f"/api/repos/{rid}", headers=as_(world.s1))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "id": rid,
        "name": "p3-planner",
        "status": "ready",
        "error": {"fatal": None, "parse_errors": []},
        "file_count": 3,
        "scrub": [  # files with redactions, by path; never the redacted values
            {"path": "a.env", "redaction_count": 1},
            {"path": "config/keys.py", "redaction_count": 3},
        ],
    }


def test_detail_of_a_failed_repo_carries_the_f5_error(world):
    rid = upload(world).json()["id"]
    repo = world.db.get(m.Repo, rid)
    repo.status = m.RepoStatus.failed
    repo.error = {"fatal": "The zip is password-protected; upload it without one."}
    world.db.commit()
    body = world.client.get(f"/api/repos/{rid}", headers=as_(world.s1)).json()
    assert body["status"] == "failed"
    assert body["error"] == {
        "fatal": "The zip is password-protected; upload it without one.",
        "parse_errors": [],
    }


def test_another_students_repo_is_404(world):
    rid = upload(world).json()["id"]
    assert world.client.get(f"/api/repos/{rid}", headers=as_(world.s2)).status_code == 404
    assert world.client.get("/api/repos/999", headers=as_(world.s1)).status_code == 404
