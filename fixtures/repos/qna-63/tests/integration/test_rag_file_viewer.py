"""
Citation tickets and the file viewer over HTTP (docs/design-rag.md §9.4, §16).

Runs on a disposable stack (disposable.py) with real MySQL and Redis; the dev
database is never used. Resources are uploaded through the API (snapshots
need no AI service), and an AI post citing them is inserted with SQL, since no
route creates AI posts. Ticket and session lifetimes are shortened for the
expiry tests (3 s and 6 s).

Run with:
    cd tests/integration && pytest test_rag_file_viewer.py -v
"""

from __future__ import annotations

import io
import pathlib
import subprocess
import time
import uuid
import zipfile

import httpx
import pytest

from .conftest import admin_headers, login_as_netid
from .disposable import DisposableDb
from .test_rag_ai_posts_http import _admin_credentials
from .test_rag_ingestion import _upload, _zip_tree

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
TICKET_TTL, SESSION_TTL = 3, 6
MD_PATH = "eval/sample_data/repo/p2-buzzer/docs/realtime.md"
PDF_PATH = "eval/sample_data/repo/lecture-10/slides.pdf"
WEB_PATH = "eval/sample_data/web/syllabus.html"
FRAGMENT = "bank of 5 slip days for the semester"


def _h(token, extra=None):
    return {"Authorization": f"Bearer {token}", **(extra or {})}


@pytest.fixture(scope="module")
def w():
    db = DisposableDb()
    db.start()
    try:
        base = db.start_backend({"FILE_TICKET_TTL_S": str(TICKET_TTL), "FILE_VIEW_SESSION_S": str(SESSION_TTL)})
        for _ in range(60):
            try:
                if httpx.get(f"{base}/api/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        u, p = _admin_credentials()
        admin = httpx.post(f"{base}/api/auth/login", json={"username": u, "password": p}).json()["access_token"]

        def course():
            return httpx.post(f"{base}/api/admin/courses", headers=admin_headers(admin),
                              json={"name": f"Viewer {uuid.uuid4().hex[:6]}", "semester": "T"}).json()["id"]  # fmt: skip

        cid, other = course(), course()
        staff, student = login_as_netid(base, admin, cid, "STAFF"), login_as_netid(base, admin, cid, "STUDENT")
        other_staff = login_as_netid(base, admin, other, "STAFF")
        other_student = login_as_netid(base, admin, other, "STUDENT")
        repo = _upload(base, cid, staff, "repository", "P2 repo", _zip_tree("eval/sample_data/repo"), "repo.zip")
        web = _upload(base, cid, staff, "syllabus", "Course Syllabus", _zip_tree(WEB_PATH), "syllabus.zip")
        other_web = _upload(base, other, other_staff, "syllabus", "Other", _zip_tree(WEB_PATH), "s.zip")

        def thread(c, token, staff_token):
            cat = httpx.post(f"{base}/api/courses/{c}/categories", json={"name": "G"}, headers=_h(staff_token)).json()["id"]
            return httpx.post(f"{base}/api/courses/{c}/questions", headers=_h(token),
                              json={"title": "Slip days?", "body": "?", "category_ids": [cat]}).json()["id"]  # fmt: skip

        qid, other_qid = thread(cid, student, staff), thread(other, other_student, other_staff)

        def ai_post(q, rows):
            db.sql(f"INSERT INTO posts (question_id, author_user_id, author_role, kind, body) VALUES ({q}, NULL, 'AI', 'ANSWER', 'Five.')")
            pid = int(db.value(f"SELECT id FROM posts WHERE question_id = {q} AND author_role = 'AI'"))
            values = ",".join(
                f"({pid}, {rank}, '{rt}', '{tk}', 'http://x/{rank}', {ou}, 'label {rank}', 'excerpt', {rid}, {sid}, "
                f"{fp}, {ls}, {le}, {pg}, {fs})"
                for rank, (rt, tk, ou, rid, sid, fp, ls, le, pg, fs) in enumerate(rows, start=1)
            )
            db.sql("INSERT INTO ai_answer_citations (post_id, `rank`, resource_type, target_kind, source_url, open_url, "
                   f"label, excerpt, resource_id, snapshot_id, file_path, line_start, line_end, page, frag_start) VALUES {values}")
            ids = db.sql(f"SELECT id FROM ai_answer_citations WHERE post_id = {pid} ORDER BY `rank`").stdout.split()
            return pid, [int(i) for i in ids]

        rs, ws = repo["current_snapshot"]["id"], web["current_snapshot"]["id"]
        pid, (c_md, c_pdf, c_web, c_ext) = ai_post(qid, [
            ("repo_markdown", "app_file", "NULL", repo["id"], rs, f"'{MD_PATH}'", 3, 5, "NULL", "NULL"),
            ("repo_pdf", "app_file", "NULL", repo["id"], rs, f"'{PDF_PATH}'", "NULL", "NULL", 3, "NULL"),
            ("syllabus", "app_file", "NULL", web["id"], ws, f"'{WEB_PATH}'", "NULL", "NULL", "NULL", f"'{FRAGMENT}'"),
            ("syllabus", "external", "'https://example.edu/s'", "NULL", "NULL", "NULL", "NULL", "NULL", "NULL", "NULL"),
        ])  # fmt: skip
        _, (c_other,) = ai_post(other_qid, [
            ("syllabus", "app_file", "NULL", other_web["id"], other_web["current_snapshot"]["id"], f"'{WEB_PATH}'",
             "NULL", "NULL", "NULL", "NULL"),
        ])  # fmt: skip
        yield dict(db=db, base=base, admin=admin, cid=cid, other=other, staff=staff, student=student,
                   other_student=other_student, qid=qid, pid=pid, repo=repo, c_md=c_md, c_pdf=c_pdf,
                   c_web=c_web, c_ext=c_ext, c_other=c_other, web=web, other_web=other_web)  # fmt: skip
    finally:
        db.stop()


def _mint(w, citation, token=None, cid=None, extra=None):
    return httpx.post(f"{w['base']}/api/courses/{cid or w['cid']}/rag/citations/{citation}/ticket",
                      headers=_h(token or w["student"], extra), timeout=10)  # fmt: skip


def _url(w, citation, **kw):
    r = _mint(w, citation, **kw)
    assert r.status_code == 200, r.text
    return r.json()["view_url"]


def _get(w, view_url, cookies=None, headers=None):
    path = view_url.split("#", 1)[0]  # browsers never send the anchor
    return httpx.get(f"{w['base']}{path}", cookies=cookies or {}, headers=headers or {}, timeout=10)


def test_first_use_sets_a_browser_bound_cookie_and_serves_the_line_view(w):
    url = _url(w, w["c_md"])
    assert url.startswith(f"/api/courses/{w['cid']}/rag/view?ticket=") and url.endswith("#L3")
    r = _get(w, url)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers["content-security-policy"].startswith("sandbox;")
    assert r.headers["referrer-policy"] == "no-referrer"
    cookie = r.headers["set-cookie"].lower()
    assert cookie.startswith("qna_fv_")
    for part in ("httponly", "samesite=strict", f"path=/api/courses/{w['cid']}/rag/view", f"max-age={SESSION_TTL}"):
        assert part in cookie, cookie
    assert "secure" not in cookie  # plain-HTTP request (§9.4, v0.7)
    assert 'id="L3" class="line hl"' in r.text and 'id="L5" class="line hl"' in r.text
    assert 'id="L6" class="line"' in r.text


def test_second_use_needs_the_cookie_and_a_cookie_only_opens_its_ticket(w):
    url = _url(w, w["c_md"])
    first = _get(w, url)
    jar = dict(first.cookies)
    assert _get(w, url).status_code == 404  # URL alone is dead after first use
    assert _get(w, url, cookies=jar).status_code == 200
    other = _url(w, w["c_md"])
    assert _get(w, other, cookies=jar).status_code == 200  # its own first use, sets its own cookie
    assert _get(w, other, cookies=jar).status_code == 404  # jar holds only the first ticket's cookie


def test_pdf_repeat_and_range_requests_get_the_whole_file(w):
    url = _url(w, w["c_pdf"])
    assert url.endswith("#page=3")
    first = _get(w, url)
    assert first.status_code == 200 and first.headers["content-type"] == "application/pdf"
    assert first.headers["accept-ranges"] == "none"
    assert first.headers["content-disposition"] == "inline; filename*=UTF-8''slides.pdf"
    size = len(first.content)
    jar = dict(first.cookies)
    for headers in ({}, {"Range": "bytes=0-1023"}, {"Range": "bytes=1024-"}, {}):
        again = _get(w, url, cookies=jar, headers=headers)
        assert again.status_code == 200 and len(again.content) == size  # never 206


def test_text_view_and_fragment_anchor(w):
    url = _url(w, w["c_web"])
    assert url.endswith("#:~:text=bank%20of%205%20slip%20days%20for%20the%20semester")
    r = _get(w, url)
    assert r.status_code == 200
    assert FRAGMENT in r.text and "<script" not in r.text.lower()


def test_secure_cookie_over_https(w):
    r = _get(w, _url(w, w["c_md"]), headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()


def test_expired_ticket_and_expired_session(w):
    url = _url(w, w["c_md"])
    time.sleep(TICKET_TTL + 1)
    assert _get(w, url).status_code == 404
    url = _url(w, w["c_md"])
    jar = dict(_get(w, url).cookies)
    time.sleep(SESSION_TTL + 1)
    assert _get(w, url, cookies=jar).status_code == 404


def test_access_rejections(w):
    assert _mint(w, w["c_md"], token=w["other_student"]).status_code == 404  # not a member
    assert _mint(w, w["c_other"]).status_code == 404  # another course's citation
    assert _mint(w, w["c_ext"]).status_code == 404  # external targets need no ticket
    assert _mint(w, 999999).status_code == 404
    r = httpx.post(f"{w['base']}/api/courses/{w['cid']}/rag/citations/{w['c_md']}/ticket", timeout=10)
    assert r.status_code == 401
    # A ticket replayed under another course's URL.
    url = _url(w, w["c_md"]).replace(f"/courses/{w['cid']}/", f"/courses/{w['other']}/")
    assert _get(w, url).status_code == 404
    assert _get(w, f"/api/courses/{w['cid']}/rag/view?ticket=not-a-ticket").status_code == 404


def test_hidden_post_citations(w):
    base, cid = w["base"], w["cid"]
    r = httpx.patch(f"{base}/api/courses/{cid}/questions/{w['qid']}/posts/{w['pid']}/hide",
                    json={"is_hidden": True}, headers=_h(w["staff"]), timeout=10)  # fmt: skip
    assert r.status_code == 200, r.text
    try:
        assert _mint(w, w["c_md"]).status_code == 404  # student
        assert _mint(w, w["c_md"], token=w["staff"], extra={"X-App-Surface": "student"}).status_code == 404
        assert _mint(w, w["c_md"], token=w["staff"]).status_code == 200
    finally:
        httpx.patch(f"{base}/api/courses/{cid}/questions/{w['qid']}/posts/{w['pid']}/hide",
                    json={"is_hidden": False}, headers=_h(w["staff"]), timeout=10)  # fmt: skip


def test_removed_member_loses_an_open_session(w):
    base, admin = w["base"], w["admin"]
    before = {u["id"] for u in httpx.get(f"{base}/api/admin/users", headers=admin_headers(admin)).json()}
    student = login_as_netid(base, admin, w["cid"], "STUDENT")
    [user_id] = {u["id"] for u in httpx.get(f"{base}/api/admin/users", headers=admin_headers(admin)).json()} - before
    url = _url(w, w["c_md"], token=student)
    jar = dict(_get(w, url).cookies)
    assert _get(w, url, cookies=jar).status_code == 200
    r = httpx.delete(f"{base}/api/admin/users/{user_id}/course-access/{w['cid']}", headers=admin_headers(admin), timeout=10)
    assert r.status_code == 204, r.text
    assert _get(w, url, cookies=jar).status_code == 404


def test_old_citation_opens_the_snapshot_it_cited(w):
    base, cid, repo = w["base"], w["cid"], w["repo"]
    old_text = (_REPO_ROOT / MD_PATH).read_text().splitlines()[2]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(MD_PATH, "# Rewritten\nnothing here is the same\n")
    r = httpx.post(f"{base}/api/courses/{cid}/rag/resources/{repo['id']}/upload", headers=_h(w["staff"]),
                   files=[("file", ("repo-v2.zip", buf.getvalue(), "application/zip"))], timeout=30)  # fmt: skip
    assert r.status_code == 201, r.text
    assert r.json()["current_snapshot"]["id"] != repo["current_snapshot"]["id"]
    page = _get(w, _url(w, w["c_md"]))
    assert page.status_code == 200
    assert "Rewritten" not in page.text
    assert old_text.split()[0] in page.text


def test_tickets_and_cookies_stay_out_of_the_backend_log(w):
    url = _url(w, w["c_md"])
    ticket = url.split("ticket=", 1)[1].split("#", 1)[0]
    r = _get(w, url)
    cookie_value = next(iter(r.cookies.values()))
    logs = subprocess.run(["docker", "logs", w["db"].backend], capture_output=True, text=True)
    text = logs.stdout + logs.stderr
    assert f"/api/courses/{w['cid']}/rag/view" in text  # the request is logged ...
    assert ticket not in text and cookie_value not in text and "ticket=" not in text  # ... without secrets


# --- Staff Resources-page tickets (§9.4 staff route) ------------------------------


def _staff_mint(w, resource, snapshot_id, path, view, token=None, cid=None, extra=None):
    return httpx.post(
        f"{w['base']}/api/courses/{cid or w['cid']}/rag/resources/{resource['id']}/files/ticket",
        json={"snapshot_id": snapshot_id, "path": path, "view": view},
        headers=_h(token or w["staff"], extra), timeout=10,
    )


@pytest.mark.parametrize(
    ("which", "path", "view", "content_type", "marker"),
    [
        ("web", WEB_PATH, "text", "text/html", FRAGMENT),
        ("web", WEB_PATH, "original", "text/html", "<script"),
        ("repo", MD_PATH, "lines", "text/html", 'id="L1"'),
        ("repo", PDF_PATH, "pdf", "application/pdf", None),
    ],
)
def test_staff_open_every_supported_view(w, which, path, view, content_type, marker):
    res = w[which]
    r = _staff_mint(w, res, res["current_snapshot"]["id"], path, view)
    assert r.status_code == 200, r.text
    url = r.json()["view_url"]
    assert "#" not in url  # whole file, no anchor
    page = _get(w, url)
    assert page.status_code == 200 and page.headers["content-type"].startswith(content_type)
    if marker:
        assert marker in page.text
    if view == "original":
        # The uploaded HTML as-is, but sandboxed: no scripts, no fetches, no same-origin.
        assert page.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert page.headers["x-content-type-options"] == "nosniff"
    if view == "text":
        assert "<script" not in page.text.lower()


def test_staff_route_rejections(w):
    web, repo, other_web = w["web"], w["repo"], w["other_web"]
    ws, rs = web["current_snapshot"]["id"], repo["current_snapshot"]["id"]
    # Students, and staff using the student app, can't use it.
    assert _staff_mint(w, web, ws, WEB_PATH, "text", token=w["student"]).status_code == 403
    assert _staff_mint(w, web, ws, WEB_PATH, "original", extra={"X-App-Surface": "student"}).status_code == 403
    # A view that doesn't suit the file.
    for res, sid, path, view in ((web, ws, WEB_PATH, "lines"), (repo, rs, MD_PATH, "original"),
                                 (repo, rs, PDF_PATH, "text"), (repo, rs, MD_PATH, "pdf")):  # fmt: skip
        r = _staff_mint(w, res, sid, path, view)
        assert r.status_code == 422 and r.json()["error"] == "VIEW_NOT_AVAILABLE", (path, view)
    # Wrong snapshot for the resource, missing path, another course's resource, unknown view.
    assert _staff_mint(w, web, rs, WEB_PATH, "text").status_code == 404
    assert _staff_mint(w, repo, rs, "eval/sample_data/repo/nope.md", "lines").status_code == 404
    assert _staff_mint(w, other_web, other_web["current_snapshot"]["id"], WEB_PATH, "text").status_code == 404
    assert _staff_mint(w, web, ws, WEB_PATH, "source").status_code == 422


def test_staff_can_open_an_older_snapshot_by_id(w):
    # test_old_citation_opens_the_snapshot_it_cited re-uploaded the repo, so the
    # fixture's snapshot is now an old one.
    repo = w["repo"]
    current = httpx.get(f"{w['base']}/api/courses/{w['cid']}/rag/resources", headers=_h(w["staff"]), timeout=10).json()
    now = next(r for r in current if r["id"] == repo["id"])["current_snapshot"]["id"]
    old = repo["current_snapshot"]["id"]
    assert now != old
    old_page = _get(w, _staff_mint(w, repo, old, MD_PATH, "lines").json()["view_url"])
    new_page = _get(w, _staff_mint(w, repo, now, MD_PATH, "lines").json()["view_url"])
    assert "Rewritten" not in old_page.text and "Rewritten" in new_page.text


def test_demoted_staff_lose_the_original_view_at_the_next_request(w):
    base, admin, web = w["base"], w["admin"], w["web"]
    before = {u["id"] for u in httpx.get(f"{base}/api/admin/users", headers=admin_headers(admin)).json()}
    staff = login_as_netid(base, admin, w["cid"], "STAFF")
    [user_id] = {u["id"] for u in httpx.get(f"{base}/api/admin/users", headers=admin_headers(admin)).json()} - before
    url = _staff_mint(w, web, web["current_snapshot"]["id"], WEB_PATH, "original", token=staff).json()["view_url"]
    jar = dict(_get(w, url).cookies)
    assert _get(w, url, cookies=jar).status_code == 200
    citation_url = _url(w, w["c_md"], token=staff)  # a citation ticket: membership only
    citation_jar = dict(_get(w, citation_url).cookies)
    r = httpx.post(f"{base}/api/admin/users/{user_id}/course-access", headers=admin_headers(admin),
                   json={"course_id": w["cid"], "role": "STUDENT"}, timeout=10)  # fmt: skip
    assert r.status_code == 204, r.text
    assert _get(w, url, cookies=jar).status_code == 404  # staff-only ticket: role re-checked
    assert _get(w, citation_url, cookies=citation_jar).status_code == 200  # still a member
