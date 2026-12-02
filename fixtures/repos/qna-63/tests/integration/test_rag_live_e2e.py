"""
Live answers end to end, with real models and disposable data
(docs/design-rag.md §6.1–§6.7).

The stack is disposable (disposable.py): its own MySQL, Redis, Chroma and
backend. Only the stateless model servers are borrowed: the dev `infinity` and
`ollama` containers are attached to the disposable network for the duration
and detached afterwards. The dev Chroma is never attached, so the disposable
backend's startup garbage collection can't see dev collections, and the dev
database is never used.

The eval syllabus and schedule are ingested into a disposable course with the
profile's default live threshold, the calibrated MiniLM baseline (0.40,
design-rag.md §12, §17.1).

Needs the dev stack's `infinity` and `ollama` running with qwen2.5:1.5b pulled;
without them the module is skipped with the reason (availability.py).

Run with:
    cd tests/integration && pytest test_rag_live_e2e.py -v
"""

from __future__ import annotations

import pathlib
import subprocess
import time
import uuid

import httpx
import pytest

from .availability import (
    BASELINE_GENERATOR,
    MINILM,
    require_compose_service,
    require_pulled_in_container,
    require_served_in_container,
)
from .conftest import admin_headers, login_as_netid
from .disposable import DisposableDb
from .test_rag_ai_posts_http import _admin_credentials
from .test_rag_ingestion import _profile, _run_to_end, _upload, _zip_tree

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
BASELINE_THRESHOLD = 0.40  # RAG_DEFAULT_THRESHOLD, calibrated for MiniLM (§17.1)
Q_IN_SCOPE = ("How many slip days does each student get?",
              "And what do slip days cover?")  # fmt: skip
Q_OUT_OF_SCOPE = ("What's the best pizza topping?", "Asking for a friend.")


def _dev_container(service: str) -> str | None:
    out = subprocess.run(["docker", "compose", "ps", "-q", service], cwd=_REPO_ROOT,
                         capture_output=True, text=True).stdout.strip()  # fmt: skip
    return out or None


def _networks(container: str) -> set[str]:
    out = subprocess.run(
        ["docker", "inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}", container],
        capture_output=True, text=True,
    ).stdout
    return set(out.split())


@pytest.fixture(scope="module")
def stack(docker_stack):
    # The disposable backend borrows the stack's Infinity and Ollama, so they
    # are asked directly whether they serve the models it will use.
    why = "attach the stack's infinity and ollama to a disposable backend"
    infinity = require_compose_service("infinity", why)
    ollama = require_compose_service("ollama", why)
    require_served_in_container(infinity, MINILM)
    require_pulled_in_container(ollama, BASELINE_GENERATOR)
    dev_chroma = _dev_container("chroma")
    db = DisposableDb()
    chroma = f"{db.tag}-chroma"
    attached: list[str] = []
    db.start()
    try:
        subprocess.run(["docker", "run", "-d", "--rm", "--name", chroma, "--network", db.tag,
                        "--network-alias", "chroma", "--tmpfs", "/data", "chromadb/chroma:1.5.9"],
                       check=True, capture_output=True)  # fmt: skip
        for container, alias in ((infinity, "infinity"), (ollama, "ollama")):
            subprocess.run(["docker", "network", "connect", "--alias", alias, db.tag, container],
                           check=True, capture_output=True)  # fmt: skip
            attached.append(container)
        assert dev_chroma is None or db.tag not in _networks(dev_chroma)
        base = db.start_backend()
        for _ in range(90):
            try:
                if httpx.get(f"{base}/api/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        yield {"db": db, "base": base, "ollama": ollama, "attached": attached}
    finally:
        for container in attached:
            subprocess.run(["docker", "network", "disconnect", db.tag, container], capture_output=True)
        subprocess.run(["docker", "rm", "-f", chroma], capture_output=True)
        db.stop()


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def world(stack):
    base = stack["base"]
    username, password = _admin_credentials()
    admin = httpx.post(f"{base}/api/auth/login", json={"username": username, "password": password},
                       timeout=10).json()["access_token"]  # fmt: skip

    def course():
        r = httpx.post(f"{base}/api/admin/courses", headers=admin_headers(admin), timeout=10,
                       json={"name": f"Live {uuid.uuid4().hex[:6]}", "semester": "Test"})  # fmt: skip
        return r.json()["id"]

    cid, no_profile_cid = course(), course()
    staff = login_as_netid(base, admin, cid, "STAFF")
    student = login_as_netid(base, admin, cid, "STUDENT")
    other_staff = login_as_netid(base, admin, no_profile_cid, "STAFF")
    other_student = login_as_netid(base, admin, no_profile_cid, "STUDENT")
    cats = {}
    for c, t in ((cid, staff), (no_profile_cid, other_staff)):
        cats[c] = httpx.post(f"{base}/api/courses/{c}/categories", json={"name": "General"},
                             headers=_h(t), timeout=10).json()["id"]  # fmt: skip

    _upload(base, cid, staff, "syllabus", "Course Syllabus",
            _zip_tree("eval/sample_data/web/syllabus.html"), "eval-syllabus.zip")  # fmt: skip
    _upload(base, cid, staff, "schedule", "Course Schedule",
            _zip_tree("eval/sample_data/web/schedule.html"), "eval-schedule.zip")  # fmt: skip
    _profile(base, cid, staff, "sliding-window")
    run = _run_to_end(base, cid, staff, "sliding-window")
    assert run["status"] == "succeeded", run
    r = httpx.post(f"{base}/api/courses/{cid}/rag/profiles/sliding-window/activate", headers=_h(staff), timeout=10)
    assert r.status_code == 200, r.text
    profile = next(p for p in httpx.get(f"{base}/api/courses/{cid}/rag/profiles", headers=_h(staff), timeout=10).json()
                   if p["name"] == "sliding-window")  # fmt: skip
    assert profile["default_threshold"] == pytest.approx(BASELINE_THRESHOLD)  # created with the default
    return {**stack, "cid": cid, "no_profile_cid": no_profile_cid, "staff": staff, "student": student,
            "other_staff": other_staff, "other_student": other_student, "cats": cats}  # fmt: skip


def _ask(w, title_body, *, cid=None, token=None):
    cid = cid or w["cid"]
    r = httpx.post(f"{w['base']}/api/courses/{cid}/questions", headers=_h(token or w["student"]), timeout=15,
                   json={"title": title_body[0], "body": title_body[1], "category_ids": [w["cats"][cid]]})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


def _thread(w, qid, *, cid=None, token=None):
    r = httpx.get(f"{w['base']}/api/courses/{cid or w['cid']}/questions/{qid}", headers=_h(token or w["staff"]),
                  timeout=10)  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


def _wait_done(w, qid, timeout=180):
    """Poll like the frontend does, until ai_pending turns false."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        t = _thread(w, qid, token=w["student"])
        if not t["ai_pending"]:
            return _thread(w, qid)  # the staff view, with ai_attempt
        time.sleep(1)
    raise AssertionError(f"question {qid} still pending after {timeout}s")


def test_course_without_a_profile_never_starts_an_attempt(world):
    q = _ask(world, ("Office hours?", "When?"), cid=world["no_profile_cid"], token=world["other_student"])
    assert q["ai_pending"] is False
    staff = _thread(world, q["id"], cid=world["no_profile_cid"], token=world["other_staff"])
    assert staff["ai_attempt"]["status"] == "skipped_no_profile"
    assert staff["posts"] == []


def test_matched_question_gets_a_cited_ai_answer(world):
    started = time.time()
    q = _ask(world, Q_IN_SCOPE)
    assert q["ai_pending"] is True and q["posts"] == []  # saved and returned before any AI work
    assert time.time() - started < 5
    done = _wait_done(world, q["id"])
    attempt = done["ai_attempt"]
    assert attempt["status"] == "answered", attempt
    assert attempt["threshold_used"] == pytest.approx(BASELINE_THRESHOLD)
    assert attempt["generation_model"] == "qwen2.5:1.5b"
    [ai] = [p for p in done["posts"] if p["author_role"] == "AI"]
    assert ai["author"] is None and ai["kind"] == "ANSWER" and ai["is_accepted"] is False
    assert ai["body"].strip()
    assert ai["citations"] and ai["citations"][0]["rank"] == 1
    assert ai["citations"][0]["label"].startswith("Course Syllabus")
    assert ai["citations"][0]["open"]["kind"] == "app_file"  # uploaded files open via tickets (§9.4)
    world["answered_qid"], world["ai_post"] = q["id"], ai["id"]


def test_staff_accept_the_ai_answer_through_the_existing_route(world):
    base, cid, qid = world["base"], world["cid"], world["answered_qid"]
    r = httpx.patch(f"{base}/api/courses/{cid}/questions/{qid}/posts/{world['ai_post']}/accept",
                    json={"is_accepted": True}, headers=_h(world["staff"]), timeout=10)  # fmt: skip
    assert r.status_code == 200, r.text
    student = _thread(world, qid, token=world["student"])
    [ai] = [p for p in student["posts"] if p["author_role"] == "AI"]
    assert ai["is_accepted"] is True and ai["accepted_by"] is not None


def test_out_of_scope_question_is_left_unanswered(world):
    q = _ask(world, Q_OUT_OF_SCOPE)
    done = _wait_done(world, q["id"])
    assert done["ai_attempt"]["status"] == "no_match"
    assert done["ai_attempt"]["top_similarity"] < BASELINE_THRESHOLD
    assert done["posts"] == []


def test_ollama_outage_fails_the_attempt_but_keeps_the_question(world):
    subprocess.run(["docker", "network", "disconnect", world["db"].tag, world["ollama"]],
                   check=True, capture_output=True)  # fmt: skip
    world["attached"].remove(world["ollama"])
    q = _ask(world, ("What is the hard cutoff for late submissions?", "Even with slip days left?"))
    done = _wait_done(world, q["id"])
    assert done["ai_attempt"]["status"] == "failed"
    assert done["ai_attempt"]["error_code"] == "ollama_error"
    assert done["status"] == "OPEN" and done["title"].startswith("What is the hard cutoff")
    assert done["posts"] == []
    # The board still works: a human answers and staff accept it.
    r = httpx.post(f"{world['base']}/api/courses/{world['cid']}/questions/{q['id']}/posts",
                   json={"kind": "ANSWER", "body": "Two days."}, headers=_h(world["staff"]), timeout=10)  # fmt: skip
    assert r.status_code == 201, r.text


def test_restart_abandons_an_unfinished_attempt(world):
    db = world["db"]
    q = _ask(world, ("Restart check", "Is this recovered?"), cid=world["no_profile_cid"], token=world["other_student"])
    db.sql(f"UPDATE ai_answer_attempts SET status = 'running' WHERE question_id = {q['id']}")
    subprocess.run(["docker", "restart", db.backend], check=True, capture_output=True)
    for _ in range(60):
        try:
            if httpx.get(f"{world['base']}/api/health", timeout=2).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    assert db.value(f"SELECT CONCAT(status, ':', error_code) FROM ai_answer_attempts WHERE question_id = {q['id']}") \
        == "failed:abandoned"
