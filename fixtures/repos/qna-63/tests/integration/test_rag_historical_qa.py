"""
Historical Q&A pairs read from the live database (docs/design-rag.md §8.4).

Threads are created through the public API; the loader and pair builder then
run *inside* the backend container (the script is piped to `docker compose
exec backend python -`), against the same database.

Run with:
    cd tests/integration && pytest test_rag_historical_qa.py -v
"""

from __future__ import annotations

import json
import pathlib
import subprocess

import httpx

from .availability import require_compose_service

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent

_SCRIPT = """
import asyncio, json
from app.database import AsyncSessionLocal
from app.services.rag.historical_qa import build_pairs, load_threads, qa_source_ref

async def main():
    async with AsyncSessionLocal() as db:
        threads = await load_threads(db, {course_id})
    pairs, skipped = build_pairs(threads, window_size=254, window_overlap=32, max_pair_tokens=1500)
    print(json.dumps({{
        "loaded": [t.question_id for t in threads],
        "pairs": {{p.question_id: p.text for p in pairs}},
        "skipped": skipped,
        "source_ref": qa_source_ref(pairs),
    }}))

asyncio.run(main())
"""


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _question(base_url, course_id, token, category_id, title, body="Body text"):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/questions",
                   json={"title": title, "body": body, "category_ids": [category_id]},
                   headers=_h(token), timeout=10.0)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _post(base_url, course_id, token, qid, body, kind="ANSWER"):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/questions/{qid}/posts",
                   json={"body": body, "kind": kind}, headers=_h(token), timeout=10.0)
    assert r.status_code == 201, r.text
    return r.json()["posts"][-1]["id"]


def _run_in_backend(course_id: int) -> dict:
    require_compose_service("backend", "build pairs inside it")
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "backend", "python", "-"],
        input=_SCRIPT.format(course_id=course_id),
        capture_output=True, text=True, cwd=_REPO_ROOT, timeout=60,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_pairs_from_real_threads(base_url, course_id, staff_token, student_token, category_id):
    q = {}
    # 1. Accepted student answer on an open thread → that answer only.
    q["accepted_student"] = _question(base_url, course_id, student_token, category_id, "Slip days?")
    _post(base_url, course_id, staff_token, q["accepted_student"], "Staff reply")
    pid = _post(base_url, course_id, student_token, q["accepted_student"], "Five slip days")
    r = httpx.patch(f"{base_url}/api/courses/{course_id}/questions/{q['accepted_student']}/posts/{pid}/accept",
                    json={"is_accepted": True}, headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 200, r.text
    # 2. Closed, staff answers (plus a follow-up) → staff answers joined.
    q["closed_staff"] = _question(base_url, course_id, student_token, category_id, "P3 due?")
    _post(base_url, course_id, staff_token, q["closed_staff"], "Oct 27")
    _post(base_url, course_id, staff_token, q["closed_staff"], "Thanks!", kind="FOLLOWUP")
    _post(base_url, course_id, staff_token, q["closed_staff"], "11:59 PM")
    # 3. Closed with only student answers → skipped_no_verified_answer.
    q["closed_student"] = _question(base_url, course_id, student_token, category_id, "Guess?")
    _post(base_url, course_id, student_token, q["closed_student"], "Maybe")
    # 4. Open, unanswered → not eligible.
    q["open"] = _question(base_url, course_id, student_token, category_id, "Still open")
    _post(base_url, course_id, staff_token, q["open"], "Not accepted")
    for key in ("closed_staff", "closed_student"):
        r = httpx.post(f"{base_url}/api/courses/{course_id}/questions/{q[key]}/close",
                       headers=_h(staff_token), timeout=10.0)
        assert r.status_code == 200, r.text

    out = _run_in_backend(course_id)
    assert out["loaded"] == sorted([q["accepted_student"], q["closed_staff"], q["closed_student"]])
    assert out["pairs"] == {
        str(q["accepted_student"]): "Q: Slip days?\n\nBody text\n\nA: Five slip days",
        str(q["closed_staff"]): "Q: P3 due?\n\nBody text\n\nA: Oct 27\n\n11:59 PM",
    }
    assert out["skipped"] == {"skipped_no_verified_answer": 1}
    assert out["source_ref"].startswith("2:")


def test_a_course_without_threads_has_no_pairs(course_id):
    out = _run_in_backend(course_id)
    assert out == {
        "loaded": [],
        "pairs": {},
        "skipped": {},
        "source_ref": "0:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    }
