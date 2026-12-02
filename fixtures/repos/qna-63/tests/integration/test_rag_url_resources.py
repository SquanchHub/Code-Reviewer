"""
Integration tests for URL-origin web resources: registration through the
SSRF guard, and re-sync (docs/design-rag.md §8.1, §8.2, §13).

The guard is exercised against real targets on the Compose network (service
names, the metadata address, loopback). A successful fetch needs internet
access from the backend container; that test skips when it has none.

Run with:
    cd tests/integration && pytest test_rag_url_resources.py -v
"""

from __future__ import annotations

import httpx
import pytest

from .availability import unavailable


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register(base_url, course_id, token, url, rtype="syllabus", **extra):
    return httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources",
        json={"type": rtype, "url": url, "display_name": "Page", **extra},
        headers=_h(token),
        timeout=40.0,
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://mysql/",
        "http://redis:6379/",
        "http://chroma:8000/api/v2/heartbeat",
        "http://backend:8000/api/health",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://localhost/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://0.0.0.0/",
        "http://10.0.0.1/",
        "https://user:<PLACEHOLDER>@example.com/",
        "https://example.com:8443/",
        "ftp://example.com/syllabus.html",
        "file:///etc/passwd",
    ],
)
def test_forbidden_urls_are_rejected_and_nothing_is_stored(base_url, course_id, staff_token, url):
    r = _register(base_url, course_id, staff_token, url)
    assert r.status_code == 422, r.text
    assert r.json() == {"error": "URL_NOT_ALLOWED", "message": "This URL is not allowed"}
    listed = httpx.get(f"{base_url}/api/courses/{course_id}/rag/resources",
                       headers=_h(staff_token), timeout=10.0)
    assert listed.json() == []


@pytest.mark.parametrize(
    "body",
    [
        {"type": "syllabus", "url": "https://example.com/", "display_name": "x", "extra": 1},
        {"type": "wiki", "url": "https://example.com/", "display_name": "x"},
        {"type": "syllabus", "url": "", "display_name": "x"},
        {"type": "syllabus", "url": "https://example.com/", "display_name": ""},
    ],
)
def test_invalid_bodies_are_422(base_url, course_id, staff_token, body):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources", json=body,
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 422 and r.json()["error"] == "VALIDATION_ERROR"


def test_resync_needs_a_url_resource(base_url, course_id, staff_token):
    r = httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources/upload",
        data={"type": "syllabus", "display_name": "S"},
        files=[("file", ("s.html", b"<h1>S</h1>", "text/html"))],
        headers=_h(staff_token), timeout=10.0,
    )
    rid = r.json()["id"]
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{rid}/resync",
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 409
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/999999999/resync",
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 404


def test_register_and_resync_a_public_page(base_url, course_id, staff_token):
    r = _register(base_url, course_id, staff_token, "https://example.com/", rtype="schedule")
    if r.status_code == 502 and r.json()["error"] in ("FETCH_CONNECT", "FETCH_TIMEOUT"):
        unavailable("needs internet access from the backend container, but fetching example.com failed to connect")
    assert r.status_code == 201, r.text
    res = r.json()
    assert (res["origin"], res["type"], res["url"]) == ("url", "schedule", "https://example.com/")
    snap = res["current_snapshot"]
    assert [f["path"] for f in snap["files"]] == ["page.html"]
    assert snap["files"][0]["content_type"].startswith("text/html")
    assert snap["source_ref"] == snap["files"][0]["sha256"]

    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{res['id']}/resync",
                   headers=_h(staff_token), timeout=40.0)
    assert r.status_code == 201, r.text
    assert r.json()["current_snapshot"]["id"] != snap["id"]
    r = httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources/{res['id']}/upload",
        files=[("file", ("s.html", b"<p>", "text/html"))],
        headers=_h(staff_token), timeout=10.0,
    )
    assert r.status_code == 409
