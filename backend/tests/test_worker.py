"""B-4 worker: queue claim (F7), scrub stage, status transitions, failures (F5), zip cleanup.

The security fixture is built and zipped at test time by fixtures/security_repo/build.py, so no
planted secret is committed (F10)."""

import importlib.util
import io
import zipfile
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import mysql

from app import models as m
from app.ingest.storage import upload_path
from app.worker import INTERNAL_ERROR, MISSING_UPLOAD, claim_query, run_once

FIXTURE_BUILD = Path(__file__).resolve().parents[2] / "fixtures" / "security_repo" / "build.py"


@pytest.fixture(scope="module")
def fixture_build():
    spec = importlib.util.spec_from_file_location("security_fixture_build", FIXTURE_BUILD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def model_calls(monkeypatch):
    calls = []
    monkeypatch.setattr("app.ai.pipeline.run_model_stages", lambda db, rid: calls.append(rid))
    return calls


@pytest.fixture
def owner(db):
    user = m.User(username="s1", password_hash="x", role=m.Role.student, display_name="S")
    course = m.Course(code="CS639", term="F26", name="Course")
    db.add_all([user, course])
    db.flush()
    db.add(m.Enrollment(course_id=course.id, user_id=user.id, course_role=m.CourseRole.student))
    db.commit()
    return user, course


def queue_repo(db, owner, uploads: Path, data: bytes | None, status=m.RepoStatus.queued):
    user, course = owner
    repo = m.Repo(owner_id=user.id, course_id=course.id, name="r", status=status)
    db.add(repo)
    db.commit()
    if data is not None:
        uploads.mkdir(exist_ok=True)
        upload_path(repo.id, uploads).write_bytes(data)
    return repo


def zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for path, text in files.items():
            zf.writestr(path, text)
    return buf.getvalue()


def stored(db, repo_id):
    return {f.path: f for f in db.scalars(select(m.RepoFile).where(m.RepoFile.repo_id == repo_id))}


def test_security_fixture_is_stored_scrubbed(db, owner, tmp_path, fixture_build, model_calls):
    info = fixture_build.build_zip(tmp_path / "fixture.zip", tmp_path / "repo")
    uploads = tmp_path / "uploads"
    repo = queue_repo(db, owner, uploads, Path(info["zip"]).read_bytes())

    assert run_once(db, uploads) is True

    db.refresh(repo)
    assert repo.status == m.RepoStatus.ready
    assert repo.error == {"fatal": None, "parse_errors": []}
    files = stored(db, repo.id)
    assert repo.file_count == len(files) > 3
    everything = "\n".join(f.content for f in files.values())
    for name, value in info["planted"].items():
        assert value not in everything, name
    for path in info["secret_files"]:  # .env, the AWS-style key, the comment token
        assert files[path].redaction_count >= 1, path
    assert files[".env"].content == "[REDACTED:env file]\n"
    assert model_calls == [repo.id]
    assert not upload_path(repo.id, uploads).exists()  # the unscrubbed zip is gone


def test_stored_file_fields_match_content(db, owner, tmp_path, model_calls):
    uploads = tmp_path / "up"
    repo = queue_repo(db, owner, uploads, zip_bytes({"a.py": "x = 1\r\ny = 2\n", "b.bin": "\0\1"}))
    run_once(db, uploads)
    files = stored(db, repo.id)
    assert list(files) == ["a.py"]  # binary files are not stored
    assert files["a.py"].content == "x = 1\ny = 2\n"
    assert files["a.py"].line_count == 2
    assert len(files["a.py"].sha256) == 64
    assert files["a.py"].redaction_count == 0


def test_empty_queue_does_nothing(db, owner, tmp_path, model_calls):
    queue_repo(db, owner, tmp_path, None, status=m.RepoStatus.ready)
    assert run_once(db, tmp_path) is False
    assert model_calls == []


def test_oldest_queued_repo_first_and_one_at_a_time(db, owner, tmp_path, model_calls):
    uploads = tmp_path / "up"
    data = zip_bytes({"a.py": "x = 1\n"})
    first = queue_repo(db, owner, uploads, data)
    second = queue_repo(db, owner, uploads, data)
    run_once(db, uploads)
    db.refresh(first)
    db.refresh(second)
    assert (first.status, second.status) == (m.RepoStatus.ready, m.RepoStatus.queued)
    run_once(db, uploads)
    db.refresh(second)
    assert second.status == m.RepoStatus.ready and model_calls == [first.id, second.id]


def test_claim_locks_and_skips_locked_rows_on_mysql():
    sql = str(claim_query().compile(dialect=mysql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in sql


@pytest.mark.parametrize(
    ("data", "in_message"),
    [(b"not a zip", "not a valid zip"),
     (zip_bytes({f"f{i}.py": "" for i in range(2001)}), "2,000")],
    ids=["corrupt", "2001 files"],
)  # fmt: skip
def test_rejected_upload_fails_with_message(db, owner, tmp_path, model_calls, data, in_message):
    uploads = tmp_path / "up"
    repo = queue_repo(db, owner, uploads, data)
    run_once(db, uploads)
    db.refresh(repo)
    assert repo.status == m.RepoStatus.failed
    assert repo.error["parse_errors"] == []
    assert in_message in repo.error["fatal"]
    assert stored(db, repo.id) == {} and model_calls == []
    assert not upload_path(repo.id, uploads).exists()


def test_missing_upload_fails(db, owner, tmp_path, model_calls):
    repo = queue_repo(db, owner, tmp_path, None)
    run_once(db, tmp_path)
    db.refresh(repo)
    assert repo.status == m.RepoStatus.failed
    assert repo.error == {"fatal": MISSING_UPLOAD, "parse_errors": []}


def test_unexpected_error_fails_without_leaking_content(db, owner, tmp_path, monkeypatch, caplog):
    def boom(db, rid):
        raise RuntimeError("secret-looking detail that must not be logged")

    monkeypatch.setattr("app.ai.pipeline.run_model_stages", boom)
    uploads = tmp_path / "up"
    repo = queue_repo(db, owner, uploads, zip_bytes({"a.py": "x = 1\n"}))
    run_once(db, uploads)
    db.refresh(repo)
    assert repo.status == m.RepoStatus.failed
    assert repo.error == {"fatal": INTERNAL_ERROR, "parse_errors": []}
    assert "secret-looking detail" not in caplog.text
    assert "RuntimeError" in caplog.text
    assert not upload_path(repo.id, uploads).exists()


def test_repo_deleted_while_processing_does_not_crash_the_worker(
    db, owner, tmp_path, monkeypatch, caplog
):
    def delete_then_fail(db, rid):
        db.delete(db.get(m.Repo, rid))  # what DELETE /repos/{id} did before it locked the row
        db.commit()
        raise RuntimeError("the repo's rows are gone")

    monkeypatch.setattr("app.ai.pipeline.run_model_stages", delete_then_fail)
    uploads = tmp_path / "up"
    repo = queue_repo(db, owner, uploads, zip_bytes({"a.py": "x = 1\n"}))
    rid = repo.id
    assert run_once(db, uploads) is True  # no exception out of the failure handler
    assert db.get(m.Repo, rid) is None
    assert "gone before it could be marked failed" in caplog.text
    assert not upload_path(rid, uploads).exists()


def test_parsing_stage_builds_the_feature_graph_and_reports_parse_errors(
    db, owner, tmp_path, model_calls
):
    uploads = tmp_path / "up"
    files = {
        "app.py": 'def helper():\n    return 1\n\n\nif __name__ == "__main__":\n    helper()\n',
        "broken.py": "def oops(:\n",
    }
    repo = queue_repo(db, owner, uploads, zip_bytes(files))
    assert run_once(db, uploads) is True
    db.refresh(repo)
    assert repo.status == m.RepoStatus.ready
    assert [e["path"] for e in repo.error["parse_errors"]] == ["broken.py"]
    names = set(db.scalars(select(m.Symbol.qualname).where(m.Symbol.repo_id == repo.id)))
    assert names == {"app.helper", "app.__main__"}
    edges = db.scalars(select(m.CallEdge).where(m.CallEdge.repo_id == repo.id)).all()
    assert [(e.call_line, e.resolved) for e in edges] == [(6, True)]
    assert db.scalar(select(m.Feature.id).where(m.Feature.repo_id == repo.id)) is not None
    assert model_calls == [repo.id]  # the model stages run after the graph is built
