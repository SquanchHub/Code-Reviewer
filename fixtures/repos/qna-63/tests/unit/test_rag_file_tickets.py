"""
Citation tickets, view sessions and the server-rendered views
(docs/design-rag.md §9.4).

Redis is an in-memory stand-in with real expiry. The database-backed and HTTP
versions are in tests/integration/test_rag_file_viewer.py.

Run with:
    cd tests/unit && pytest test_rag_file_tickets.py -v
"""

from __future__ import annotations

import json
import logging
import time

import pytest
from starlette.requests import Request

from app.common.exceptions import NotFoundError
from app.common.logging import StripQueryStrings
from app.config import settings
from app.routers.rag import _secure_cookie
from app.services.rag import file_tickets, viewer


class FakeRedis:
    def __init__(self):
        self.data: dict[str, tuple[str, float]] = {}

    def _live(self, key):
        item = self.data.get(key)
        if item and item[1] < time.monotonic():
            del self.data[key]
            return None
        return item

    async def set(self, key, value, ex):
        self.data[key] = (value, time.monotonic() + ex)

    async def get(self, key):
        item = self._live(key)
        return item[0] if item else None

    async def getdel(self, key):
        item = self._live(key)
        self.data.pop(key, None)
        return item[0] if item else None


PAYLOAD = {"user_id": "u1", "course_id": 7, "resource_id": 3, "snapshot_id": 9,
           "path": "repo/a.md", "view": "lines", "lines": [3, 5]}  # fmt: skip
TICKET = "A" * 43


async def _seed(redis, ticket=TICKET, payload=PAYLOAD, ttl=30):
    await redis.set(f"file_ticket:{ticket}", json.dumps(payload), ex=ttl)


# --- redemption ------------------------------------------------------------------


async def test_first_use_consumes_the_ticket_and_opens_a_cookie_bound_session():
    redis = FakeRedis()
    await _seed(redis)
    grant = await file_tickets.redeem(redis, course_id=7, ticket=TICKET, cookies={})
    assert grant.payload == PAYLOAD
    name, value = grant.new_cookie
    assert name == file_tickets.cookie_name(TICKET) and name.startswith("qna_fv_")
    assert f"file_ticket:{TICKET}" not in redis.data
    # Redis holds hashes only: neither the ticket nor the cookie value appears.
    stored = json.dumps(redis.data)
    assert TICKET not in stored and value not in stored

    again = await file_tickets.redeem(
        redis, course_id=7, ticket=TICKET, cookies={name: value}
    )
    assert again.payload == PAYLOAD and again.new_cookie is None


@pytest.mark.parametrize(
    "cookies",
    [{}, {"qna_fv_wrong": "x"}, "wrong-value"],
    ids=["no-cookie", "other-cookie-name", "wrong-cookie-value"],
)
async def test_reuse_without_the_right_cookie_is_404(cookies):
    redis = FakeRedis()
    await _seed(redis)
    grant = await file_tickets.redeem(redis, course_id=7, ticket=TICKET, cookies={})
    if cookies == "wrong-value":
        cookies = {grant.new_cookie[0]: "not-the-value"}
    with pytest.raises(NotFoundError):
        await file_tickets.redeem(redis, course_id=7, ticket=TICKET, cookies=cookies)


async def test_a_cookie_only_opens_its_own_ticket():
    redis = FakeRedis()
    other = "B" * 43
    await _seed(redis)
    await _seed(redis, other)
    first = await file_tickets.redeem(redis, course_id=7, ticket=TICKET, cookies={})
    await file_tickets.redeem(redis, course_id=7, ticket=other, cookies={})
    with pytest.raises(NotFoundError):
        await file_tickets.redeem(
            redis,
            course_id=7,
            ticket=other,
            cookies={first.new_cookie[0]: first.new_cookie[1]},
        )


async def test_expired_ticket_and_expired_session_are_404(monkeypatch):
    redis = FakeRedis()
    await _seed(redis, ttl=0.05)
    time.sleep(0.1)
    with pytest.raises(NotFoundError):
        await file_tickets.redeem(redis, course_id=7, ticket=TICKET, cookies={})

    monkeypatch.setattr(settings, "FILE_VIEW_SESSION_S", 0.05)
    await _seed(redis)
    grant = await file_tickets.redeem(redis, course_id=7, ticket=TICKET, cookies={})
    time.sleep(0.1)
    with pytest.raises(NotFoundError):
        await file_tickets.redeem(
            redis, course_id=7, ticket=TICKET, cookies=dict([grant.new_cookie])
        )


@pytest.mark.parametrize("ticket", ["", "short", "A" * 42 + "!", "A" * 44, "../../etc"])
async def test_malformed_tickets_are_404_without_touching_redis(ticket):
    redis = FakeRedis()
    with pytest.raises(NotFoundError):
        await file_tickets.redeem(redis, course_id=7, ticket=ticket, cookies={})


async def test_a_ticket_only_works_under_its_own_course_url():
    redis = FakeRedis()
    await _seed(redis)
    with pytest.raises(NotFoundError):
        await file_tickets.redeem(redis, course_id=8, ticket=TICKET, cookies={})


# --- views -------------------------------------------------------------------------


def test_text_view_escapes_everything_and_keeps_blocks():
    html = (b"<html><head><title>x</title><script>alert(1)</script></head><body>"
            b"<h2>Late &amp; policy</h2><p>Five <b>slip</b> days &lt;img src=x onerror=alert(1)&gt;</p>"
            b"<nav>menu</nav></body></html>")  # fmt: skip
    r = viewer.render("text", "web/syllabus.html", html, "text/html")
    body = r.body.decode()
    assert "<h2>Late &amp; policy</h2>" in body
    assert "<p>Five slip days &lt;img src=x onerror=alert(1)&gt;</p>" in body
    assert "<script" not in body and "menu" not in body
    assert r.headers["content-security-policy"].startswith("sandbox;")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["referrer-policy"] == "no-referrer"


def test_lines_view_numbers_every_line_and_highlights_the_cited_range():
    source = b"# Title\r\nline two\n<b>three</b>\nfour\n"
    r = viewer.render("lines", "repo/a.md", source, "text/markdown", lines=[2, 3])
    body = r.body.decode()
    assert '<span id="L1" class="line" data-n="1"># Title</span>' in body
    assert '<span id="L2" class="line hl" data-n="2">line two</span>' in body
    assert (
        '<span id="L3" class="line hl" data-n="3">&lt;b&gt;three&lt;/b&gt;</span>'
        in body
    )
    assert '<span id="L4" class="line" data-n="4">four</span>' in body
    assert "lines 2–3" in body


def test_original_view_is_the_uploaded_html_under_a_strict_sandbox():
    html = b"<html><body><script>alert(1)</script><p>hi</p></body></html>"
    r = viewer.render("original", "web/s.html", html, "text/html; charset=utf-8")
    assert r.body == html  # unmodified: the sandbox, not rewriting, makes it safe
    assert r.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert r.headers["content-type"] == "text/html; charset=utf-8"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert viewer.render("original", "web/s.html", html, "application/octet-stream").media_type == "text/html"


def test_pdf_is_served_whole_inline():
    r = viewer.render(
        "pdf", "repo/slides/week 3.pdf", b"%PDF-1.4 fake", "application/pdf"
    )
    assert r.media_type == "application/pdf" and r.body == b"%PDF-1.4 fake"
    assert r.headers["accept-ranges"] == "none"
    assert r.headers["content-disposition"] == "inline; filename*=UTF-8''week%203.pdf"
    assert "content-security-policy" not in r.headers


# --- cookie Secure flag and logs ---------------------------------------------------------


def _request(scheme="http", forwarded=None):
    headers = [(b"x-forwarded-proto", forwarded.encode())] if forwarded else []
    return Request(
        {
            "type": "http",
            "scheme": scheme,
            "headers": headers,
            "path": "/",
            "server": ("x", 80),
        }
    )


@pytest.mark.parametrize(
    ("override", "scheme", "forwarded", "secure"),
    [
        (None, "http", None, False),  # the documented HTTP deployment
        (None, "http", "https", True),  # behind nginx with TLS
        (None, "http", "https, http", True),
        (None, "https", None, True),
        (True, "http", None, True),
        (False, "http", "https", False),
    ],
)
def test_secure_flag_follows_the_actual_scheme(
    monkeypatch, override, scheme, forwarded, secure
):
    monkeypatch.setattr(settings, "FILE_VIEW_COOKIE_SECURE", override)
    assert _secure_cookie(_request(scheme, forwarded)) is secure


def test_access_log_lines_lose_their_query_string():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/api/courses/1/rag/view?ticket=SECRET", "1.1", 200), None)  # fmt: skip
    assert StripQueryStrings().filter(record)
    assert "SECRET" not in record.getMessage()
    assert "/api/courses/1/rag/view" in record.getMessage()
