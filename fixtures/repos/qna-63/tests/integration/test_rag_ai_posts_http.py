"""
AI posts over HTTP: effective-role views and hiding (docs/design-rag.md §6.1,
§6.2, §6.10).

No route can create an AI post, so this module runs its own disposable stack
(see disposable.py) and inserts one AI post, its citations and its attempt
with SQL. The dev database is never touched.

Checked through the real API:
- students get `author: null`, citations and `ai_pending`, but no staff-only keys;
- staff get the hide fields and `ai_attempt`, and staff using the student app
  (`X-App-Surface: student`) get exactly the student view;
- only effective staff can hide, only AI posts can be hidden, and hiding
  removes the post from non-staff detail, post_count and has_accepted_answer
  without deleting anything or touching acceptance;
- staff accept an AI answer through the existing accept route.

Run with:
    cd tests/integration && pytest test_rag_ai_posts_http.py -v
"""

from __future__ import annotations

import pathlib
import time
import uuid

import httpx
import pytest

from .conftest import admin_headers, login_as_netid
from .disposable import DisposableDb

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
STUDENT_APP = {"X-App-Surface": "student"}


def _admin_credentials() -> tuple[str, str]:
    env = {}
    env_path = _REPO_ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep:
                env[key.strip()] = value.strip()
    return env.get("ADMIN_USERNAME", "admin"), env.get("ADMIN_PASSWORD", "change_me_admin")


@pytest.fixture(scope="module")
def stack():
    disposable = DisposableDb()
    disposable.start()
    try:
        base_url = disposable.start_backend()
        for _ in range(60):
            try:
                if httpx.get(f"{base_url}/api/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        yield disposable, base_url
    finally:
        disposable.stop()


@pytest.fixture(scope="module")
def world(stack):
    db, base = stack
    username, password = _admin_credentials()
    r = httpx.post(f"{base}/api/auth/login", json={"username": username, "password": password}, timeout=10)
    assert r.status_code == 200, r.text
    admin = r.json()["access_token"]

    def course():
        r = httpx.post(f"{base}/api/admin/courses", headers=admin_headers(admin), timeout=10,
                       json={"name": f"AI posts {uuid.uuid4().hex[:6]}", "semester": "Test"})  # fmt: skip
        assert r.status_code == 201, r.text
        return r.json()["id"]

    cid, other_cid = course(), course()
    staff = login_as_netid(base, admin, cid, "STAFF")
    student = login_as_netid(base, admin, cid, "STUDENT")
    other_staff = login_as_netid(base, admin, other_cid, "STAFF")

    h = lambda t, extra=None: {"Authorization": f"Bearer {t}", **(extra or {})}  # noqa: E731
    r = httpx.post(f"{base}/api/courses/{cid}/categories", json={"name": "General"}, headers=h(staff), timeout=10)
    cat = r.json()["id"]
    r = httpx.post(f"{base}/api/courses/{cid}/questions", headers=h(student), timeout=10,
                   json={"title": "Slip days?", "body": "How many?", "category_ids": [cat]})  # fmt: skip
    qid = r.json()["id"]
    r = httpx.post(f"{base}/api/courses/{cid}/questions/{qid}/posts", headers=h(staff), timeout=10,
                   json={"kind": "ANSWER", "body": "See the syllabus."})  # fmt: skip
    human_pid = r.json()["posts"][-1]["id"]

    db.sql(
        f"INSERT INTO posts (question_id, author_user_id, author_role, kind, body) "
        f"VALUES ({qid}, NULL, 'AI', 'ANSWER', 'Each student gets 5 slip days.');"
    )
    ai_pid = int(db.value(f"SELECT id FROM posts WHERE question_id = {qid} AND author_role = 'AI'"))
    db.sql(
        "INSERT INTO ai_answer_citations (post_id, `rank`, resource_type, target_kind, source_url, "
        "open_url, label, excerpt, line_start, line_end, question_id) VALUES "
        f"({ai_pid}, 1, 'syllabus', 'external', 'https://example.edu/syllabus', "
        "'https://example.edu/syllabus#:~:text=slip%20days', 'Syllabus § Late Policy', "
        "'Each student has a bank of 5 slip days', NULL, NULL, NULL),"
        f"({ai_pid}, 2, 'repo_markdown', 'app_file', 'http://x/files/docs/p2.md', NULL, "
        "'P2 repo · docs/p2.md · lines 3–9', 'Due dates', 3, 9, NULL),"
        f"({ai_pid}, 3, 'historical_qa', 'thread', 'http://x/student/questions/1', NULL, "
        "'Earlier thread: Late work?', 'Q: Late work?', NULL, NULL, 1);"
        # Every question gets an attempt row at creation (here skipped_no_profile:
        # the course has no profile); turn it into what finalize would write.
        f"UPDATE ai_answer_attempts SET status = 'answered', post_id = {ai_pid}, "
        f"ingestion_profile = 'sliding-window', embedding_model = 'sentence-transformers/all-MiniLM-L6-v2', "
        f"generation_model = 'qwen2.5:1.5b', threshold_used = 0.6, top_similarity = 0.71, "
        f"system_prompt = 'SECRET PROMPT' WHERE question_id = {qid};"
    )
    return {"db": db, "base": base, "cid": cid, "other_cid": other_cid, "qid": qid,
            "ai": ai_pid, "human": human_pid, "staff": staff, "student": student,
            "other_staff": other_staff, "h": h}  # fmt: skip


def _get(w, token, extra=None, path=""):
    url = f"{w['base']}/api/courses/{w['cid']}/questions{path}"
    r = httpx.get(url, headers=w["h"](token, extra), timeout=10)
    assert r.status_code == 200, r.text
    return r.json()


def _hide(w, token, pid, hidden, extra=None, cid=None):
    url = f"{w['base']}/api/courses/{cid or w['cid']}/questions/{w['qid']}/posts/{pid}/hide"
    return httpx.patch(url, json={"is_hidden": hidden}, headers=w["h"](token, extra), timeout=10)


def _counts(w):
    return w["db"].value(
        "SELECT CONCAT_WS(',', (SELECT COUNT(*) FROM posts), (SELECT COUNT(*) FROM ai_answer_citations), "
        "(SELECT COUNT(*) FROM ai_answer_attempts))"
    )


STAFF_POST_KEYS = {"is_hidden", "hidden_by", "hidden_at"}


def test_student_view_of_an_ai_post(world):
    detail = _get(world, world["student"], path=f"/{world['qid']}")
    ai = next(p for p in detail["posts"] if p["id"] == world["ai"])
    assert ai["author"] is None and ai["author_role"] == "AI"
    assert [c["open"]["kind"] for c in ai["citations"]] == ["external", "app_file", "thread"]
    assert ai["citations"][0]["open"]["url"].endswith("#:~:text=slip%20days")
    # Non-ASCII labels survive exactly (§, en dash, middle dot).
    assert [c["label"] for c in ai["citations"]] == [
        "Syllabus § Late Policy",
        "P2 repo · docs/p2.md · lines 3–9",
        "Earlier thread: Late work?",
    ]
    assert ai["citations"][1]["open"] == {"kind": "app_file", "citation_id": ai["citations"][1]["open"]["citation_id"],
                                          "view": "lines", "lines": {"start": 3, "end": 9}}  # fmt: skip
    assert ai["citations"][2]["open"] == {"kind": "thread", "question_id": 1}
    assert detail["ai_pending"] is False
    assert "ai_attempt" not in detail
    assert all(STAFF_POST_KEYS.isdisjoint(p) for p in detail["posts"])


def test_staff_view_and_staff_on_the_student_app(world):
    staff = _get(world, world["staff"], path=f"/{world['qid']}")
    assert staff["ai_attempt"]["status"] == "answered"
    assert staff["ai_attempt"]["top_similarity"] == pytest.approx(0.71)
    assert "system_prompt" not in staff["ai_attempt"]
    assert all(p["is_hidden"] is False for p in staff["posts"])

    as_student = _get(world, world["staff"], STUDENT_APP, path=f"/{world['qid']}")
    student = _get(world, world["student"], path=f"/{world['qid']}")
    assert as_student == student


def test_only_effective_staff_can_hide(world):
    before = _counts(world)
    assert _hide(world, world["student"], world["ai"], True).status_code == 403
    assert _hide(world, world["staff"], world["ai"], True, STUDENT_APP).status_code == 403
    # Staff of another course can't reach this question.
    assert _hide(world, world["other_staff"], world["ai"], True).status_code == 404
    assert _hide(world, world["other_staff"], world["ai"], True, cid=world["other_cid"]).status_code == 404
    staff = _get(world, world["staff"], path=f"/{world['qid']}")
    assert all(p["is_hidden"] is False for p in staff["posts"])
    assert _counts(world) == before


def test_only_ai_posts_can_be_hidden(world):
    assert _hide(world, world["staff"], world["human"], True).status_code == 409
    assert _hide(world, world["staff"], 999999, True).status_code == 404


def test_accepting_then_hiding_an_ai_answer(world):
    base, cid, qid = world["base"], world["cid"], world["qid"]
    r = httpx.patch(f"{base}/api/courses/{cid}/questions/{qid}/posts/{world['ai']}/accept",
                    json={"is_accepted": True}, headers=world["h"](world["staff"]), timeout=10)  # fmt: skip
    assert r.status_code == 200, r.text
    ai = next(p for p in r.json()["posts"] if p["id"] == world["ai"])
    assert ai["is_accepted"] is True and ai["accepted_by"] is not None  # a human accepted it
    [summary] = _get(world, world["student"])
    assert (summary["post_count"], summary["has_accepted_answer"]) == (2, True)

    before = _counts(world)
    r = _hide(world, world["staff"], world["ai"], True)
    assert r.status_code == 200, r.text
    staff_ai = next(p for p in r.json()["posts"] if p["id"] == world["ai"])
    assert staff_ai["is_hidden"] is True and staff_ai["hidden_by"] is not None
    assert staff_ai["is_accepted"] is True  # hiding never touches acceptance
    assert _counts(world) == before  # nothing deleted

    student = _get(world, world["student"], path=f"/{qid}")
    assert [p["id"] for p in student["posts"]] == [world["human"]]
    [student_summary] = _get(world, world["student"])
    assert (student_summary["post_count"], student_summary["has_accepted_answer"]) == (1, False)
    [staff_summary] = _get(world, world["staff"])
    assert (staff_summary["post_count"], staff_summary["has_accepted_answer"]) == (2, True)
    assert _get(world, world["staff"], STUDENT_APP, path=f"/{qid}") == student


def test_human_posting_still_works_and_respects_hiding(world):
    base, cid, qid = world["base"], world["cid"], world["qid"]
    r = httpx.post(f"{base}/api/courses/{cid}/questions/{qid}/posts", headers=world["h"](world["student"]),
                   json={"kind": "FOLLOWUP", "body": "Thanks!"}, timeout=10)  # fmt: skip
    assert r.status_code == 201, r.text
    posts = r.json()["posts"]
    assert [p["author_role"] for p in posts] == ["STAFF", "STUDENT"]  # hidden AI post omitted
    assert posts[-1]["author"]["display_name"]


def test_unhiding_restores_the_post_for_students(world):
    r = _hide(world, world["staff"], world["ai"], False)
    assert r.status_code == 200, r.text
    ai = next(p for p in r.json()["posts"] if p["id"] == world["ai"])
    assert (ai["is_hidden"], ai["hidden_by"], ai["hidden_at"]) == (False, None, None)
    student = _get(world, world["student"], path=f"/{world['qid']}")
    assert world["ai"] in [p["id"] for p in student["posts"]]
    [summary] = _get(world, world["student"])
    assert summary["has_accepted_answer"] is True
