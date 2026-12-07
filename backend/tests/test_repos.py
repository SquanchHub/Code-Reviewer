"""B-3: POST /repos, GET /repos, GET /repos/{id} (spec: API; workplan §4.4, F9, F16).

Requests sign in with a real session cookie (V-2, ``auth_helpers.cookie_header``). Mastery comes
from a TEST-ONLY fallback (tests/fallbacks.py) until V-4 lands: ``app.mastery`` has no
``band_counts`` yet, so band counts are zeros. The security fixture is built at test time (F10)."""

import asyncio
import importlib
import importlib.util
import io
import json
import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import fallbacks
import pytest
from auth_helpers import cookie_header
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.dialects import mysql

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
        client=TestClient(app), app=app,
    )  # fmt: skip


def as_(user) -> dict[str, str]:
    return cookie_header(user)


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


class Chunked:
    """A multipart body sent with chunked transfer (no Content-Length), as a client that
    streams the upload would send it. ``sent`` counts the bytes the server pulled."""

    def __init__(self, fields: dict[str, str], filename: str, data_size: int):
        self.boundary = "vivaboundary"
        head = "".join(
            f'--{self.boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
            for k, v in fields.items()
        )
        head += (
            f"--{self.boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        )
        self.parts = [head.encode()]
        self.data_size, self.sent = data_size, 0

    def __iter__(self):
        chunk = b"x" * MB
        for part in self.parts:
            self.sent += len(part)
            yield part
        for _ in range(self.data_size // MB):
            self.sent += len(chunk)
            yield chunk
        tail = f"\r\n--{self.boundary}--\r\n".encode()
        self.sent += len(tail)
        yield tail

    def post(self, w, path):
        """POST straight to the ASGI app, one chunk per receive() call. (TestClient reads the
        whole body before the app runs, so it can't show where the stream was cut off.)"""
        chunks = iter(self)
        sent: list[dict] = []
        headers = {**as_(w.s1), "content-type": f"multipart/form-data; boundary={self.boundary}"}
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
            "root_path": "", "server": ("test", 80), "client": ("test", 1),
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]
            + [(b"transfer-encoding", b"chunked")],
        }  # fmt: skip

        async def receive():
            chunk = next(chunks, None)
            if chunk is None:
                return {"type": "http.request", "body": b"", "more_body": False}
            return {"type": "http.request", "body": chunk, "more_body": True}

        async def send(message):
            sent.append(message)

        asyncio.run(w.app(scope, receive, send))
        status = next(m["status"] for m in sent if m["type"] == "http.response.start")
        body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
        return SimpleNamespace(
            status_code=status, text=body.decode(), json=lambda: json.loads(body)
        )


def test_chunked_upload_over_20_mb_stops_at_the_limit(world):
    body = Chunked({"course_id": str(world.cs639.id)}, "big.zip", 40 * MB)
    r = body.post(world, "/api/repos")
    assert r.status_code == 413, r.text
    assert r.json()["code"] == "zip_too_large" and "20 MB" in r.json()["detail"]
    # The stream was cut off near the limit, not read to the end and spooled first.
    assert body.sent < 22 * MB
    assert repo_count(world.db) == 0 and leftover_files(world) == []


def test_chunked_upload_under_the_limit_still_works(world):
    body = Chunked({"course_id": str(world.cs639.id)}, "p3.zip", 0)
    body.parts.append(SMALL_ZIP)
    r = body.post(world, "/api/repos")
    assert r.status_code == 202, r.text
    assert repo_count(world.db) == 1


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


# === B-6: features, graph, files, delete, spec ===============================================

ROUTES_PY = """from fastapi import APIRouter
router = APIRouter()


@router.post("/plan")
def create_plan(x):
    return plan_week(x) + helper()
"""
PLANNER_PY = """class Planner:
    def week(self):
        return 1


def plan_week(x):
    return Planner().week()
"""
SEED_PY = """def main():
    pass


if __name__ == "__main__":
    plan_week(1)
"""


def build_graph(w, owner=None):
    """A ready repo with two features, built by hand (B-5's extractor is a separate MR).

    Feature A (route POST /plan): create_plan -> plan_week -> Planner.week, plus an unresolved
    call to helper(). plan_week also calls seed.__main__, which belongs to feature B only."""
    db = w.db
    owner = owner or w.s1
    repo = m.Repo(owner_id=owner.id, course_id=w.cs639.id, name="g", status=m.RepoStatus.ready)
    db.add(repo)
    db.flush()

    def file(path, text):
        f = m.RepoFile(repo_id=repo.id, path=path, sha256="0" * 64,
                       line_count=text.count("\n"), content=text)  # fmt: skip
        db.add(f)
        db.flush()
        return f

    routes = file("api/routes.py", ROUTES_PY)
    planner = file("services/planner.py", PLANNER_PY)
    seed = file("seed.py", SEED_PY)

    def sym(f, qualname, kind, start, end, entry=None):
        s = m.Symbol(repo_id=repo.id, file_id=f.id, qualname=qualname, kind=kind,
                     start_line=start, end_line=end, is_entry_point=entry is not None,
                     entry_kind=entry)  # fmt: skip
        db.add(s)
        db.flush()
        return s

    K, E = m.SymbolKind, m.EntryKind
    create = sym(routes, "api.routes.create_plan", K.function, 6, 7, E.route)
    plan = sym(planner, "services.planner.plan_week", K.function, 6, 7)
    week = sym(planner, "services.planner.Planner.week", K.method, 2, 3)
    main = sym(seed, "seed.__main__", K.function, 5, 6, E.main)

    fa = m.Feature(repo_id=repo.id, entry_symbol_id=create.id, name="Plan create",
                   summary="Creates a weekly plan.")  # fmt: skip
    fb = m.Feature(repo_id=repo.id, entry_symbol_id=main.id)  # name pending
    db.add_all([fa, fb])
    db.flush()
    for feature, members in ((fa, (create, plan, week)), (fb, (main,))):
        for depth, s in enumerate(members):
            db.add(m.FeatureSymbol(feature_id=feature.id, symbol_id=s.id, depth=depth))

    def edge(caller, callee, text, line):
        e = m.CallEdge(repo_id=repo.id, caller_id=caller.id,
                       callee_id=callee.id if callee else None, callee_text=text,
                       resolved=callee is not None, call_line=line)  # fmt: skip
        db.add(e)
        db.flush()
        return e

    edges = SimpleNamespace(
        to_plan=edge(create, plan, "plan_week", 7),
        to_helper=edge(create, None, "helper", 7),
        to_week=edge(plan, week, "Planner().week", 7),
        to_main=edge(plan, main, "seed.__main__", 7),  # resolved, but outside feature A
    )
    db.commit()
    return SimpleNamespace(repo=repo, files=SimpleNamespace(routes=routes, planner=planner,
                           seed=seed), create=create, plan=plan, week=week, main=main,
                           fa=fa, fb=fb, edges=edges)  # fmt: skip


def answer_on(w, g, symbol, feature, band, user=None):
    """One answer by `user` (default s1) on a fresh question about `symbol`; band None = not
    scored."""
    db = w.db
    q = m.Question(
        repo_id=g.repo.id, feature_id=feature.id, symbol_id=symbol.id,
        type=m.QuestionType.why, text="Why?", cite_file_id=symbol.file_id,
        cite_start=symbol.start_line, cite_end=symbol.end_line, verified=True,
    )  # fmt: skip
    s = m.ReviewSession(repo_id=g.repo.id, user_id=(user or w.s1).id, time_budget_min=20)
    db.add_all([q, s])
    db.flush()
    a = m.Answer(session_id=s.id, question_id=q.id, text="because",
                 band=m.Band(band) if band else None)  # fmt: skip
    db.add(a)
    db.commit()
    return a


def get_ok(w, url, user=None):
    r = w.client.get(url, headers=as_(user or w.s1))
    assert r.status_code == 200, r.text
    return r.json()


def test_features_list(world):
    g = build_graph(world)
    rows = get_ok(world, f"/api/repos/{g.repo.id}/features")
    assert rows == [
        {
            "id": g.fa.id,
            "name": "Plan create",
            "entry": {"symbol_id": g.create.id, "qualname": "api.routes.create_plan",
                      "entry_kind": "route", "path": "api/routes.py", "line": 6,
                      "label": "POST /plan"},  # fmt: skip
            "node_count": 3,
        },
        {
            "id": g.fb.id,
            "name": None,  # naming pending
            "entry": {"symbol_id": g.main.id, "qualname": "seed.__main__", "entry_kind": "main",
                      "path": "seed.py", "line": 5, "label": "__main__ seed.py"},  # fmt: skip
            "node_count": 1,
        },
    ]


def test_features_empty_while_queued(world):
    rid = upload(world).json()["id"]
    assert get_ok(world, f"/api/repos/{rid}/features") == []


def test_graph_nodes_edges_and_labels(world):
    g = build_graph(world)
    body = get_ok(world, f"/api/repos/{g.repo.id}/features/{g.fa.id}/graph")
    assert body["feature"] == {"id": g.fa.id, "name": "Plan create", "summary": None}
    nodes = {n["id"]: n for n in body["nodes"]}
    assert [n["id"] for n in body["nodes"]] == [g.create.id, g.plan.id, g.week.id]  # by depth
    assert nodes[g.create.id] == {
        "id": g.create.id, "qualname": "api.routes.create_plan", "label": "POST /plan",
        "kind": "function", "file_id": g.files.routes.id, "path": "api/routes.py",
        "start_line": 6, "end_line": 7, "is_entry_point": True, "band": "not_yet",
    }  # fmt: skip
    assert nodes[g.week.id]["label"] == "Planner.week" and nodes[g.week.id]["kind"] == "method"
    assert nodes[g.plan.id]["label"] == "plan_week"

    edges = {e["id"]: e for e in body["edges"]}
    assert set(edges) == {g.edges.to_plan.id, g.edges.to_helper.id, g.edges.to_week.id}
    assert edges[g.edges.to_helper.id] == {
        "id": g.edges.to_helper.id, "source": g.create.id, "target": None,
        "callee_text": "helper", "resolved": False, "call_line": 7,
    }  # fmt: skip  (dashed edge to a ghost node)
    assert edges[g.edges.to_plan.id]["target"] == g.plan.id
    assert edges[g.edges.to_plan.id]["resolved"] is True


def test_node_band_is_the_latest_scored_answer_f2(world):
    g = build_graph(world)
    answer_on(world, g, g.plan, g.fa, "weak")
    answer_on(world, g, g.plan, g.fa, "strong")  # latest scored answer wins
    answer_on(world, g, g.plan, g.fa, None)  # not scored: ignored
    answer_on(world, g, g.week, g.fa, "partial", user=world.s2)  # someone else's: ignored
    graph = get_ok(world, f"/api/repos/{g.repo.id}/features/{g.fa.id}/graph")
    nodes = {n["id"]: n["band"] for n in graph["nodes"]}
    assert nodes == {g.create.id: "not_yet", g.plan.id: "strong", g.week.id: "not_yet"}


def test_summary_only_after_a_scored_answer_in_that_feature_f3(world):
    g = build_graph(world)
    url = f"/api/repos/{g.repo.id}/features/{g.fa.id}/graph"
    answer_on(world, g, g.plan, g.fa, None)  # attempted but not scored
    answer_on(world, g, g.main, g.fb, "strong")  # scored, but in feature B
    assert get_ok(world, url)["feature"]["summary"] is None
    answer_on(world, g, g.plan, g.fa, "weak")
    assert get_ok(world, url)["feature"]["summary"] == "Creates a weekly plan."
    assert "summary" not in str(get_ok(world, url)["nodes"])  # nodes carry no model text


def test_file_lines(world):
    g = build_graph(world)
    url = f"/api/repos/{g.repo.id}/files/{g.files.routes.id}"
    assert get_ok(world, f"{url}?start=5&end=6") == {
        "file_id": g.files.routes.id, "path": "api/routes.py", "start": 5, "end": 6,
        "lines": ['@router.post("/plan")', "def create_plan(x):"],
    }  # fmt: skip
    assert get_ok(world, f"{url}?start=7&end=7")["lines"] == ["    return plan_week(x) + helper()"]


@pytest.mark.parametrize(
    ("query", "code"),
    [("start=0&end=2", "out_of_range"), ("start=1&end=8", "out_of_range"),
     ("start=3&end=2", "bad_range"), ("start=1", "bad_range"), ("", "bad_range"),
     ("start=1&end=501", "range_too_long")],
)  # fmt: skip
def test_file_lines_bad_ranges(world, query, code):
    g = build_graph(world)
    r = world.client.get(f"/api/repos/{g.repo.id}/files/{g.files.routes.id}?{query}",
                         headers=as_(world.s1))  # fmt: skip
    assert r.status_code == 400 and r.json()["code"] == code


def test_ids_from_another_repo_or_owner_are_404(world):
    mine, theirs = build_graph(world), build_graph(world, owner=world.s2)
    for url in (
        f"/api/repos/{mine.repo.id}/features/{theirs.fa.id}/graph",
        f"/api/repos/{mine.repo.id}/files/{theirs.files.routes.id}?start=1&end=1",
        f"/api/repos/{mine.repo.id}/features/999/graph",
    ):
        r = world.client.get(url, headers=as_(world.s1))
        assert r.status_code == 404 and r.json()["code"] == "not_found", url
    for url in (
        f"/api/repos/{theirs.repo.id}/features",
        f"/api/repos/{theirs.repo.id}/features/{theirs.fa.id}/graph",
        f"/api/repos/{theirs.repo.id}/files/{theirs.files.routes.id}?start=1&end=1",
    ):
        assert world.client.get(url, headers=as_(world.s1)).status_code == 404, url
    r = world.client.delete(f"/api/repos/{theirs.repo.id}", headers=as_(world.s1))
    assert r.status_code == 404
    r = world.client.post(f"/api/repos/{theirs.repo.id}/spec", headers=as_(world.s1),
                          files={"file": ("spec.md", b"x")})  # fmt: skip
    assert r.status_code == 404
    assert world.db.get(m.Repo, theirs.repo.id) is not None


def test_delete_removes_everything_derived(world):
    g = build_graph(world)
    answer_on(world, g, g.plan, g.fa, "weak")
    world.db.add(m.AssignmentSpec(repo_id=g.repo.id, filename="s.md", content="x"))
    world.db.commit()
    r = world.client.delete(f"/api/repos/{g.repo.id}", headers=as_(world.s1))
    assert r.status_code == 204 and r.content == b""
    world.db.expire_all()
    for model in (m.Repo, m.RepoFile, m.Symbol, m.CallEdge, m.Feature, m.FeatureSymbol,
                  m.Question, m.ReviewSession, m.Answer, m.AssignmentSpec):  # fmt: skip
        assert world.db.scalar(select(func.count()).select_from(model)) == 0, model.__name__
    assert world.db.get(m.Course, world.cs639.id) is not None  # the course stays


def test_delete_a_queued_repo_removes_its_zip(world):
    rid = upload(world).json()["id"]
    assert leftover_files(world) == [f"{rid}.zip"]
    assert world.client.delete(f"/api/repos/{rid}", headers=as_(world.s1)).status_code == 204
    assert leftover_files(world) == [] and repo_count(world.db) == 0
    assert world.client.get(f"/api/repos/{rid}", headers=as_(world.s1)).status_code == 404


@pytest.mark.parametrize("status", [m.RepoStatus.scrubbing, m.RepoStatus.parsing])
def test_delete_refused_while_the_worker_is_on_it(world, status):
    rid = upload(world).json()["id"]
    world.db.get(m.Repo, rid).status = status
    world.db.commit()
    r = world.client.delete(f"/api/repos/{rid}", headers=as_(world.s1))
    assert r.status_code == 409 and r.json()["code"] == "repo_busy"
    assert repo_count(world.db) == 1


def test_delete_checks_the_status_on_a_locked_row_on_mysql():
    from app.routers.repos import locked_repo_query

    sql = str(locked_repo_query(1).compile(dialect=mysql.dialect()))
    assert sql.rstrip().endswith("FOR UPDATE")
    assert locked_repo_query(1).get_execution_options()["populate_existing"] is True


def post_spec(w, rid, data, filename="assignment.md"):
    return w.client.post(f"/api/repos/{rid}/spec", headers=as_(w.s1),
                         files={"file": (filename, data, "text/markdown")})  # fmt: skip


def stored_spec(w, rid):
    w.db.expire_all()
    return w.db.scalar(select(m.AssignmentSpec).where(m.AssignmentSpec.repo_id == rid))


def test_spec_upload_and_replace(world):
    rid = upload(world).json()["id"]
    r = post_spec(world, rid, "﻿Build a planner.\n".encode())
    assert r.status_code == 200, r.text
    assert r.json() == {"repo_id": rid, "filename": "assignment.md", "bytes": 20}
    assert stored_spec(world, rid).content == "Build a planner.\n"  # BOM removed
    assert post_spec(world, rid, b"Second version", filename="../v2.txt").status_code == 200
    spec = stored_spec(world, rid)
    assert (spec.filename, spec.content) == ("v2.txt", "Second version")
    assert world.db.scalar(select(func.count()).select_from(m.AssignmentSpec)) == 1


def test_spec_is_scrubbed_before_it_is_stored(world):
    spec = importlib.util.spec_from_file_location("security_fixture_build", FIXTURE_BUILD)
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    v = build.planted_values()  # F10: fake values from the generator, none in git
    id_var, sk_var = "AWS_ACCESS_" + "KEY_ID", "AWS_" + "SECRET_" + "ACCESS_KEY"
    text = (
        "# Notes API\n\nUse these to test the backup:\n"
        f'{id_var} = "{v["aws_access_key_id"]}"\n'
        f'{sk_var} = "{v["aws_secret_access_key"]}"\n'
    )
    rid = upload(world).json()["id"]
    r = post_spec(world, rid, text.encode())
    assert r.status_code == 200, r.text
    assert r.json()["bytes"] == len(text.encode())  # the size of what was uploaded
    content = stored_spec(world, rid).content
    assert v["aws_access_key_id"] not in content and v["aws_secret_access_key"] not in content
    assert "[REDACTED:" in content and content.startswith("# Notes API\n")


def test_spec_limit_is_50_kb(world):
    rid = upload(world).json()["id"]
    assert post_spec(world, rid, b"a" * (50 * 1024)).status_code == 200
    r = post_spec(world, rid, b"a" * (50 * 1024 + 1))
    assert r.status_code == 413 and r.json()["code"] == "spec_too_large"
    r = post_spec(world, rid, b"a" * (200 * 1024))  # refused from Content-Length
    assert r.status_code == 413 and r.json()["code"] == "spec_too_large"
    assert len(stored_spec(world, rid).content) == 50 * 1024  # the accepted one is kept


def test_chunked_spec_over_the_limit_stops_early(world):
    rid = upload(world).json()["id"]
    body = Chunked({}, "spec.md", 4 * MB)
    r = body.post(world, f"/api/repos/{rid}/spec")
    assert r.status_code == 413 and r.json()["code"] == "spec_too_large"
    assert body.sent < 2 * MB
    assert stored_spec(world, rid) is None


@pytest.mark.parametrize(
    ("data", "code"),
    [(b"\x00\x01binary", "not_text"), (b"\xff\xfe latin", "not_text"), (b"  \n", "empty_spec")],
)
def test_spec_must_be_text(world, data, code):
    rid = upload(world).json()["id"]
    r = post_spec(world, rid, data)
    assert r.status_code == 400 and r.json()["code"] == code
    assert stored_spec(world, rid) is None


def test_the_real_app_serves_every_repo_route(world, client_as):
    # The tests above mount the router on their own app; this checks app.main mounts it too.
    from app.main import app

    served = app.openapi()["paths"]  # app.routes nests included routers, so use the schema
    for route in repos.router.routes:
        for method in route.methods:
            assert method.lower() in served.get("/api" + route.path, {}), (method, route.path)
    assert TestClient(app).get("/api/repos").status_code == 401
    res = client_as("s1").get("/api/repos")
    assert res.status_code == 200
    assert res.json() == []
