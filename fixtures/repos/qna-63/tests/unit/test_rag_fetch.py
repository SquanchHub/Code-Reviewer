"""
Unit tests for the SSRF guard and the web-page fetch (docs/design-rag.md
§8.2; §16: private, loopback, link-local and metadata IPs are rejected;
redirect re-validation; userinfo rejected).

Run with:
    cd tests/unit && pytest test_rag_fetch.py -v
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.services.rag.fetch import FetchError, fetch_page
from app.services.rag.net_safety import UrlNotAllowed, check_url, resolve_public

PUBLIC = "93.184.215.14"
PUBLIC6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"


def _resolver(table: dict[str, list[str]]):
    async def resolve(host: str, port: int) -> list[str]:
        return table.get(host, [])

    return resolve


PUBLIC_DNS = _resolver({"cs.example.edu": [PUBLIC], "other.example.edu": [PUBLIC]})


# ---------------------------------------------------------------------------
# URL shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "ftp://cs.example.edu/a",
        "file:///etc/passwd",
        "gopher://cs.example.edu/",
        "https://user:<PLACEHOLDER>@cs.example.edu/",
        "https://user@cs.example.edu/",
        "https://cs.example.edu:8080/",
        "http://cs.example.edu:22/",
        "https:///nohost",
        "https://cs.example.edu/a b",
        "https://cs.example.edu/\n",
        "cs.example.edu/syllabus",
        "",
    ],
)
def test_bad_url_shapes_are_rejected(url):
    with pytest.raises(UrlNotAllowed):
        check_url(url)


@pytest.mark.parametrize(
    ("url", "port"),
    [
        ("https://cs.example.edu/syllabus.html", 443),
        ("http://cs.example.edu/", 80),
        ("https://cs.example.edu:443/x?y=1", 443),
        ("http://CS.Example.EDU:80/x#frag", 80),
    ],
)
def test_good_url_shapes(url, port):
    target = check_url(url)
    assert target.port == port
    assert target.host == "cs.example.edu"


# ---------------------------------------------------------------------------
# Address checks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.1",
        "172.18.0.3",  # a Docker service such as mysql
        "192.168.1.10",
        "127.0.0.1",
        "169.254.169.254",  # the GCP metadata server
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "ff02::1",
        "::",
    ],
)
def test_non_public_addresses_are_rejected(address):
    resolver = _resolver({"h.example.edu": [address]})
    with pytest.raises(UrlNotAllowed):
        asyncio.run(resolve_public("h.example.edu", 443, resolver))


def test_any_non_public_address_rejects_the_host():
    resolver = _resolver({"h.example.edu": [PUBLIC, "10.0.0.5"]})
    with pytest.raises(UrlNotAllowed):
        asyncio.run(resolve_public("h.example.edu", 443, resolver))


def test_unresolvable_host_is_rejected():
    with pytest.raises(UrlNotAllowed):
        asyncio.run(resolve_public("nowhere.example.edu", 443, _resolver({})))


def test_public_addresses_pass():
    resolver = _resolver({"h.example.edu": [PUBLIC, PUBLIC6]})
    assert asyncio.run(resolve_public("h.example.edu", 443, resolver)) == [
        PUBLIC,
        PUBLIC6,
    ]


@pytest.mark.parametrize(
    "literal", ["127.0.0.1", "[::1]", "169.254.169.254", "[fd00::1]"]
)
def test_ip_literal_hosts_are_checked_without_dns(literal):
    with pytest.raises(UrlNotAllowed):
        asyncio.run(fetch_page(f"http://{literal}/", resolver=_resolver({})))


def test_ip_literal_public_host_is_allowed():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/html"}, content=b"<p>x</p>"
        )

    page = asyncio.run(
        fetch_page(
            f"http://{PUBLIC}/a",
            resolver=_resolver({}),
            transport=httpx.MockTransport(handler),
        )
    )
    assert page.data == b"<p>x</p>" and seen[0].url.host == PUBLIC


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------


def _fetch(url, handler, **kw):
    return asyncio.run(
        fetch_page(
            url,
            resolver=kw.pop("resolver", PUBLIC_DNS),
            transport=httpx.MockTransport(handler),
            **kw,
        )
    )


def _html(body=b"<h1>Syllabus</h1>", ctype="text/html; charset=utf-8"):
    return httpx.Response(200, headers={"content-type": ctype}, content=body)


def test_connects_to_the_validated_ip_with_the_original_host():
    seen = []

    def handler(request):
        seen.append(request)
        return _html()

    page = _fetch("https://cs.example.edu/syllabus.html?x=1", handler)
    request = seen[0]
    assert request.url.host == PUBLIC and request.url.scheme == "https"
    assert request.url.raw_path == b"/syllabus.html?x=1"
    assert request.headers["host"] == "cs.example.edu"
    assert request.extensions["sni_hostname"] == "cs.example.edu"
    assert page.data == b"<h1>Syllabus</h1>"
    assert page.content_type == "text/html; charset=utf-8"
    assert page.final_url == "https://cs.example.edu/syllabus.html?x=1"


def test_ipv6_addresses_are_bracketed():
    seen = []

    def handler(request):
        seen.append(request)
        return _html()

    _fetch(
        "http://cs.example.edu/",
        handler,
        resolver=_resolver({"cs.example.edu": [PUBLIC6]}),
    )
    assert seen[0].url.host == PUBLIC6


def test_redirects_are_followed_and_revalidated():
    hops = []

    def handler(request):
        hops.append((request.headers["host"], request.url.raw_path))
        if request.headers["host"] == "cs.example.edu":
            return httpx.Response(
                302, headers={"location": "https://other.example.edu/final"}
            )
        if request.url.raw_path == b"/final":
            return httpx.Response(301, headers={"location": "/page"})
        return _html()

    page = _fetch("https://cs.example.edu/start", handler)
    assert hops == [
        ("cs.example.edu", b"/start"),
        ("other.example.edu", b"/final"),
        ("other.example.edu", b"/page"),
    ]
    assert page.final_url == "https://other.example.edu/page"


@pytest.mark.parametrize(
    "location",
    [
        "http://169.254.169.254/latest/meta-data/",
        "http://mysql:3306/",
        "http://127.0.0.1/",
        "ftp://x/",
    ],
)
def test_redirect_to_a_forbidden_target_is_rejected(location):
    resolver = _resolver({"cs.example.edu": [PUBLIC], "mysql": ["172.18.0.3"]})

    def handler(request):
        return httpx.Response(302, headers={"location": location})

    with pytest.raises(UrlNotAllowed):
        _fetch("https://cs.example.edu/", handler, resolver=resolver)


def test_too_many_redirects():
    def handler(request):
        return httpx.Response(302, headers={"location": "/again"})

    with pytest.raises(FetchError) as exc:
        _fetch("https://cs.example.edu/", handler)
    assert exc.value.code == "too_many_redirects"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx.Response(404, headers={"content-type": "text/html"}), "fetch_status"),
        (httpx.Response(302), "fetch_status"),  # redirect without Location
        (
            httpx.Response(
                200, headers={"content-type": "application/pdf"}, content=b"%PDF"
            ),
            "fetch_content_type",
        ),
        (httpx.Response(200, content=b"<p>"), "fetch_content_type"),
    ],
)
def test_bad_responses(response, code):
    with pytest.raises(FetchError) as exc:
        _fetch("https://cs.example.edu/", lambda r: response)
    assert exc.value.code == code


def test_body_over_the_cap_is_rejected_while_streaming():
    chunks_sent = []

    async def body():
        for _ in range(100):
            chunks_sent.append(1)
            yield b"x" * 1024

    def handler(request):
        return httpx.Response(
            200, headers={"content-type": "text/html"}, content=body()
        )

    with pytest.raises(FetchError) as exc:
        _fetch("https://cs.example.edu/", handler, max_bytes=10 * 1024)
    assert exc.value.code == "fetch_too_large"
    assert len(chunks_sent) < 100  # stopped early, not read to the end


def test_declared_length_over_the_cap_is_rejected():
    def handler(request):
        return httpx.Response(
            200,
            headers={"content-type": "text/html", "content-length": "999999"},
            content=b"x" * 999999,
        )

    with pytest.raises(FetchError) as exc:
        _fetch("https://cs.example.edu/", handler, max_bytes=1000)
    assert exc.value.code == "fetch_too_large"


def test_overall_timeout():
    async def slow(request):
        await asyncio.sleep(5)
        return _html()

    with pytest.raises(FetchError) as exc:
        _fetch("https://cs.example.edu/", slow, timeout=0.2)
    assert exc.value.code == "fetch_timeout"


def test_connection_errors_are_mapped():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(FetchError) as exc:
        _fetch("https://cs.example.edu/", handler)
    assert exc.value.code == "fetch_connect"
