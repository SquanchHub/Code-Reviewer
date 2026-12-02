"""
Integration tests for re-sync / re-upload with re-ingestion
(docs/design-rag.md §8.1; §16: re-sync creates a new snapshot without
deleting the resource; re-sync with a profile that has an active run →
snapshot created, 409 for the re-ingest).

Run with:
    cd tests/integration && pytest test_rag_resync.py -v
"""

from __future__ import annotations

import io
import pathlib
import time
import zipfile

import httpx

from .availability import require_chroma, require_embedding_model, unavailable

_ROOT = pathlib.Path(__file__).parents[2]
MINILM = "sentence-transformers/all-MiniLM-L6-v2"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _repo_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted((_ROOT / "eval/sample_data/repo").rglob("*")):
            if f.is_file():
                z.writestr(str(f.relative_to(_ROOT)), f.read_bytes())
    return buf.getvalue()


def _upload(base_url, course_id, token, html=b"<h1>Policy</h1><p>Five slip days.</p>"):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/upload",
                   data={"type": "syllabus", "display_name": "S"},
                   files=[("file", ("s.html", html, "text/html"))], headers=_h(token), timeout=30.0)
    assert r.status_code == 201, r.text
    return r.json()


def _reupload(base_url, course_id, token, rid, html, profile=None):
    data = {"profile": profile} if profile is not None else {}
    return httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{rid}/upload",
                      data=data, files=[("file", ("s.html", html, "text/html"))],
                      headers=_h(token), timeout=30.0)


def _profile(base_url, course_id, token, name):
    # Creating a profile checks that Infinity serves its model, and every
    # caller goes on to ingest into Chroma.
    require_embedding_model(base_url, course_id, token, MINILM)
    require_chroma(base_url, course_id, token)
    chunking = {t: {"method": "sliding", "size": 254, "overlap": 32}
                for t in ("syllabus", "schedule", "repo_markdown", "repo_pdf")}
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles",
                   json={"name": name, "embedding_model": MINILM, "chunking": chunking},
                   headers=_h(token), timeout=20.0)
    assert r.status_code == 201, r.text


def _wait(base_url, course_id, token, run_id):
    for _ in range(480):
        run = httpx.get(f"{base_url}/api/courses/{course_id}/rag/runs/{run_id}",
                        headers=_h(token), timeout=10.0).json()
        if run["status"] in ("succeeded", "failed"):
            return run
        time.sleep(0.5)
    raise AssertionError("run did not finish")


def _current(base_url, course_id, token, rid):
    listed = httpx.get(f"{base_url}/api/courses/{course_id}/rag/resources",
                       headers=_h(token), timeout=10.0).json()
    return next(r for r in listed if r["id"] == rid)["current_snapshot"]


def test_reupload_into_a_named_profile(base_url, course_id, staff_token):
    res = _upload(base_url, course_id, staff_token)
    _profile(base_url, course_id, staff_token, "named")
    r = _reupload(base_url, course_id, staff_token, res["id"], b"<p>Six slip days now.</p>", "named")
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["id"] == res["id"]  # the resource is kept, never re-created
    assert body["current_snapshot"]["id"] != res["current_snapshot"]["id"]
    run = _wait(base_url, course_id, staff_token, body["ingest_run"]["id"])
    assert run["status"] == "succeeded" and run["profile"] == "named"
    assert run["source_refs"][str(res["id"])] == body["current_snapshot"]["source_ref"]


def test_without_a_profile_the_active_one_is_used(base_url, course_id, staff_token):
    res = _upload(base_url, course_id, staff_token)
    r = _reupload(base_url, course_id, staff_token, res["id"], b"<p>v2</p>")
    assert r.status_code == 201 and r.json()["ingest_run"] is None  # no active profile yet

    _profile(base_url, course_id, staff_token, "live")
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles/live/ingest",
                   headers=_h(staff_token), timeout=20.0)
    assert _wait(base_url, course_id, staff_token, r.json()["id"])["status"] == "succeeded"
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles/live/activate",
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 200

    r = _reupload(base_url, course_id, staff_token, res["id"], b"<p>v3</p>")
    assert r.status_code == 201, r.text
    assert r.json()["ingest_run"]["profile"] == "live"
    assert _wait(base_url, course_id, staff_token, r.json()["ingest_run"]["id"])["status"] == "succeeded"


def test_busy_profile_keeps_the_snapshot_and_returns_409(base_url, course_id, staff_token):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/upload",
                   data={"type": "repository", "display_name": "Repo"},
                   files=[("file", ("r.zip", _repo_zip(), "application/zip"))],
                   headers=_h(staff_token), timeout=30.0)
    res = _upload(base_url, course_id, staff_token)
    _profile(base_url, course_id, staff_token, "busy")
    first = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles/busy/ingest",
                       headers=_h(staff_token), timeout=20.0)
    assert first.status_code == 202
    before = _current(base_url, course_id, staff_token, res["id"])
    r = _reupload(base_url, course_id, staff_token, res["id"], b"<p>changed</p>", "busy")
    assert r.status_code == 409, r.text
    assert r.json()["error"] == "RUN_ACTIVE"
    assert "snapshot was stored" in r.json()["message"]
    after = _current(base_url, course_id, staff_token, res["id"])
    assert after["id"] != before["id"]  # stored and current despite the 409
    _wait(base_url, course_id, staff_token, first.json()["id"])


def test_a_missing_profile_is_404_before_anything_is_stored(base_url, course_id, staff_token):
    res = _upload(base_url, course_id, staff_token)
    r = _reupload(base_url, course_id, staff_token, res["id"], b"<p>new</p>", "nope")
    assert r.status_code == 404
    assert _current(base_url, course_id, staff_token, res["id"])["id"] == res["current_snapshot"]["id"]


def test_resync_body_is_strict(base_url, course_id, staff_token):
    res = _upload(base_url, course_id, staff_token)
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{res['id']}/resync",
                   json={"profile": "x", "extra": 1}, headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 422


def test_resync_a_url_page_into_a_profile(base_url, course_id, staff_token):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources",
                   json={"type": "syllabus", "url": "https://example.com/", "display_name": "P"},
                   headers=_h(staff_token), timeout=40.0)
    if r.status_code == 502:
        unavailable("needs internet access from the backend container, but fetching example.com failed")
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    snapshot = r.json()["current_snapshot"]["id"]
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{rid}/resync",
                   json={"profile": "nope"}, headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 404  # checked before fetching: nothing stored
    assert _current(base_url, course_id, staff_token, rid)["id"] == snapshot
    _profile(base_url, course_id, staff_token, "web")
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{rid}/resync",
                   json={"profile": "web"}, headers=_h(staff_token), timeout=40.0)
    assert r.status_code == 201, r.text
    assert r.json()["id"] == rid
    run = _wait(base_url, course_id, staff_token, r.json()["ingest_run"]["id"])
    assert run["status"] == "succeeded" and run["counts"]["syllabus"] >= 1
