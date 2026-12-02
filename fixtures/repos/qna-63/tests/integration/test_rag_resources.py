"""
Integration tests for RAG resource routes: upload fallback, re-upload,
listing, archive/unarchive, and access rules (docs/design-rag.md §8.1, §8.2,
§13, §16).

Run with:
    cd tests/integration && pytest test_rag_resources.py -v
"""

from __future__ import annotations

import io
import pathlib
import zipfile

import httpx
import pytest

from .conftest import admin_headers, login_as_netid

_ROOT = pathlib.Path(__file__).parents[2]
_SAMPLE = _ROOT / "eval" / "sample_data"
MISSING_COURSE = 999_999_999


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _zip(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in entries:
            z.writestr(name, data)
    return buf.getvalue()


def _eval_zip(*rel: str) -> bytes:
    """Like `zip -X -r` run from the repo root (§8.2)."""
    entries = []
    for r in rel:
        p = _ROOT / r
        files = sorted(p.rglob("*")) if p.is_dir() else [p]
        entries += [(str(f.relative_to(_ROOT)), f.read_bytes()) for f in files if f.is_file()]
    return _zip(entries)


def _upload(base_url, course_id, token, rtype, name, *, file=None, files=None):
    data = {"type": rtype, "display_name": name}
    if file is not None:
        multipart = [("file", file)]
    else:
        multipart = [("files", f) for f in files]
    return httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources/upload",
        data=data,
        files=multipart,
        headers=_h(token),
        timeout=30.0,
    )


def _paths(resource: dict) -> list[str]:
    return [f["path"] for f in resource["current_snapshot"]["files"]]


# ---------------------------------------------------------------------------
# Upload for every type
# ---------------------------------------------------------------------------


def test_upload_single_html_file(base_url, course_id, staff_token):
    html = (_SAMPLE / "web" / "syllabus.html").read_bytes()
    r = _upload(base_url, course_id, staff_token, "syllabus", "Syllabus",
                file=("syllabus.html", html, "text/html"))
    assert r.status_code == 201, r.text
    res = r.json()
    assert (res["type"], res["origin"], res["display_name"]) == ("syllabus", "upload", "Syllabus")
    assert res["url"] is None and res["archived_at"] is None
    snap = res["current_snapshot"]
    assert (snap["file_count"], snap["total_bytes"], snap["skipped"]) == (1, len(html), {})
    assert snap["files"] == [
        {"path": "syllabus.html", "content_type": "text/html", "size": len(html),
         "sha256": snap["files"][0]["sha256"]}
    ]
    assert len(snap["source_ref"]) == 64


def test_eval_zips_store_repo_relative_paths(base_url, course_id, staff_token):
    """§16 evaluation procedure, step 2: the three zips, uploaded once."""
    uploads = [
        ("syllabus", "eval-syllabus.zip", "eval/sample_data/web/syllabus.html"),
        ("schedule", "eval-schedule.zip", "eval/sample_data/web/schedule.html"),
        ("repository", "eval-repo.zip", "eval/sample_data/repo"),
    ]
    for rtype, zname, rel in uploads:
        r = _upload(base_url, course_id, staff_token, rtype, zname,
                    file=(zname, _eval_zip(rel), "application/zip"))
        assert r.status_code == 201, r.text
        paths = _paths(r.json())
        assert paths and all(p.startswith("eval/sample_data/") for p in paths)
    assert "eval/sample_data/repo/p2-buzzer/docs/realtime.md" in paths
    assert "eval/sample_data/repo/lecture-10/slides.pdf" in paths


def test_folder_upload_keeps_browser_relative_paths(base_url, course_id, staff_token):
    files = [
        ("repo/p2-buzzer/instructions.md", b"# P2\n", "text/markdown"),
        ("repo/p2-buzzer/docs/realtime.md", b"# RT\n", "text/markdown"),
        ("repo/p2-buzzer/app.js", b"x", "text/javascript"),
    ]
    r = _upload(base_url, course_id, staff_token, "repository", "Repo folder", files=files)
    assert r.status_code == 201, r.text
    res = r.json()
    assert _paths(res) == ["repo/p2-buzzer/docs/realtime.md", "repo/p2-buzzer/instructions.md"]
    assert res["current_snapshot"]["skipped"] == {"unsupported_type": 1}


@pytest.mark.parametrize(
    ("rtype", "file", "error"),
    [
        ("syllabus", ("notes.md", b"# x", "text/markdown"), "UPLOAD_BAD_EXTENSION"),
        ("repository", ("evil.zip", _zip([("../x.md", b"x")]), "application/zip"), "UPLOAD_UNSAFE_PATH"),
        ("schedule", ("two.zip", _zip([("a.html", b"<p>"), ("b.html", b"<p>")]), "application/zip"), "UPLOAD_HTML_COUNT"),
        ("repository", ("fake.pdf", b"<html>", "application/pdf"), "UPLOAD_NOT_A_PDF"),
    ],
)
def test_rejected_uploads_are_422_with_a_code(base_url, course_id, staff_token, rtype, file, error):
    r = _upload(base_url, course_id, staff_token, rtype, "Bad", file=file)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == error
    listed = httpx.get(f"{base_url}/api/courses/{course_id}/rag/resources",
                       headers=_h(staff_token), timeout=10.0)
    assert listed.json() == []  # nothing stored


def test_upload_needs_exactly_one_of_file_or_files(base_url, course_id, staff_token):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/upload",
                   data={"type": "syllabus", "display_name": "x"}, headers=_h(staff_token),
                   timeout=10.0)
    assert r.status_code == 422
    assert r.json()["error"] == "UPLOAD_BAD_SHAPE"


def test_folder_upload_is_repository_only(base_url, course_id, staff_token):
    r = _upload(base_url, course_id, staff_token, "syllabus", "x",
                files=[("web/a.html", b"<p>", "text/html")])
    assert r.status_code == 422 and r.json()["error"] == "UPLOAD_FOLDER_NOT_ALLOWED"


def test_invalid_form_fields_are_redacted_422(base_url, course_id, staff_token):
    r = _upload(base_url, course_id, staff_token, "wiki", "x",
                file=("a.md", b"# x", "text/markdown"))
    assert r.status_code == 422
    body = r.json()
    assert body["error"] == "VALIDATION_ERROR" and "wiki" not in r.text


# ---------------------------------------------------------------------------
# Re-upload, listing, archive (§8.1)
# ---------------------------------------------------------------------------


def test_reupload_creates_a_new_current_snapshot(base_url, course_id, staff_token):
    r = _upload(base_url, course_id, staff_token, "repository", "Repo",
                file=("r.zip", _zip([("r/a.md", b"# one")]), "application/zip"))
    res = r.json()
    first = res["current_snapshot"]
    r = httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources/{res['id']}/upload",
        files=[("file", ("r.zip", _zip([("r/a.md", b"# two"), ("r/b.md", b"# b")]), "application/zip"))],
        headers=_h(staff_token), timeout=30.0,
    )
    assert r.status_code == 201, r.text
    second = r.json()["current_snapshot"]
    assert second["id"] != first["id"] and second["source_ref"] != first["source_ref"]
    assert _paths(r.json()) == ["r/a.md", "r/b.md"]
    listed = httpx.get(f"{base_url}/api/courses/{course_id}/rag/resources",
                       headers=_h(staff_token), timeout=10.0).json()
    assert [x["current_snapshot"]["id"] for x in listed] == [second["id"]]


def test_reupload_uses_the_resource_type(base_url, course_id, staff_token):
    r = _upload(base_url, course_id, staff_token, "syllabus", "S",
                file=("s.html", b"<h1>S</h1>", "text/html"))
    rid = r.json()["id"]
    r = httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources/{rid}/upload",
        files=[("file", ("notes.md", b"# x", "text/markdown"))],
        headers=_h(staff_token), timeout=10.0,
    )
    assert r.status_code == 422 and r.json()["error"] == "UPLOAD_BAD_EXTENSION"


def test_archive_and_unarchive(base_url, course_id, staff_token):
    r = _upload(base_url, course_id, staff_token, "schedule", "Sched",
                file=("s.html", b"<h1>S</h1><p>x</p>", "text/html"))
    rid = r.json()["id"]
    url = f"{base_url}/api/courses/{course_id}/rag/resources/{rid}"
    r = httpx.post(f"{url}/archive", headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 200 and r.json()["archived_at"] is not None
    assert httpx.post(f"{url}/archive", headers=_h(staff_token), timeout=10.0).status_code == 409
    listed = httpx.get(f"{base_url}/api/courses/{course_id}/rag/resources",
                       headers=_h(staff_token), timeout=10.0).json()
    assert listed[0]["archived_at"] is not None  # still listed, flagged
    r = httpx.post(f"{url}/unarchive", headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 200 and r.json()["archived_at"] is None
    assert httpx.post(f"{url}/unarchive", headers=_h(staff_token), timeout=10.0).status_code == 409


def test_resource_ids_are_course_scoped(base_url, admin_token, course_id, staff_token):
    r = _upload(base_url, course_id, staff_token, "schedule", "S",
                file=("s.html", b"<p>x</p>", "text/html"))
    rid = r.json()["id"]
    other = httpx.post(f"{base_url}/api/admin/courses", json={"name": "Other", "semester": "T"},
                       headers=admin_headers(admin_token), timeout=10.0).json()["id"]
    other_staff = login_as_netid(base_url, admin_token, other, "STAFF")
    for suffix in ("archive", "unarchive"):
        r = httpx.post(f"{base_url}/api/courses/{other}/rag/resources/{rid}/{suffix}",
                       headers=_h(other_staff), timeout=10.0)
        assert r.status_code == 404
    r = httpx.post(f"{base_url}/api/courses/{other}/rag/resources/{rid}/upload",
                   files=[("file", ("s.html", b"<p>", "text/html"))],
                   headers=_h(other_staff), timeout=10.0)
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Access (§13): auth, then course, then role
# ---------------------------------------------------------------------------

_ROUTES = [
    ("GET", "resources"),
    ("POST", "resources"),
    ("POST", "resources/1/resync"),
    ("POST", "resources/upload"),
    ("POST", "resources/1/upload"),
    ("POST", "resources/1/archive"),
    ("POST", "resources/1/unarchive"),
    ("GET", "profiles"),
    ("POST", "profiles"),
    ("PATCH", "profiles/x"),
    ("POST", "profiles/x/activate"),
    ("POST", "profiles/x/ingest"),
    ("GET", "runs/1"),
    ("GET", "status"),
    # Sent without a body: auth and the course are checked before the body (§10).
    ("POST", "compare"),
]


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_admin_gets_404_for_a_missing_course(base_url, admin_token, method, path):
    r = httpx.request(method, f"{base_url}/api/courses/{MISSING_COURSE}/rag/{path}",
                      headers=admin_headers(admin_token), timeout=10.0)
    assert r.status_code == 404, r.text


def test_bodyless_compare_for_a_missing_course_is_404_not_a_validation_422(base_url, admin_token):
    r = httpx.post(f"{base_url}/api/courses/{MISSING_COURSE}/rag/compare",
                   headers=admin_headers(admin_token), timeout=10.0)
    assert r.status_code == 404, r.text
    assert r.json()["error"] == "NOT_FOUND"


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_students_get_403(base_url, course_id, student_token, method, path):
    r = httpx.request(method, f"{base_url}/api/courses/{course_id}/rag/{path}",
                      headers=_h(student_token), timeout=10.0)
    assert r.status_code == 403, r.text


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_staff_on_the_student_surface_get_403(base_url, course_id, staff_token, method, path):
    headers = {**_h(staff_token), "X-App-Surface": "student"}
    r = httpx.request(method, f"{base_url}/api/courses/{course_id}/rag/{path}",
                      headers=headers, timeout=10.0)
    assert r.status_code == 403, r.text


@pytest.mark.parametrize(("method", "path"), _ROUTES)
def test_non_members_get_404_and_anonymous_401(base_url, admin_token, course_id, method, path):
    other = httpx.post(f"{base_url}/api/admin/courses", json={"name": "Other", "semester": "T"},
                       headers=admin_headers(admin_token), timeout=10.0).json()["id"]
    outsider = login_as_netid(base_url, admin_token, other, "STAFF")
    url = f"{base_url}/api/courses/{course_id}/rag/{path}"
    assert httpx.request(method, url, headers=_h(outsider), timeout=10.0).status_code == 404
    assert httpx.request(method, url, timeout=10.0).status_code == 401
