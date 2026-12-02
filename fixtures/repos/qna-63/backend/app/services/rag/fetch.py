"""
Fetching a course web page for a URL-origin resource (docs/design-rag.md §8.2).

Every hop is checked by `net_safety`, and the request goes to the validated
IP, not the hostname: the URL's host goes in the Host header and, for https,
in the TLS SNI, so the certificate is still verified against the hostname.
Redirects are followed by hand (≤ MAX_REDIRECTS), re-validating each hop.
The body is streamed under a byte cap (after any content decoding), and the
whole fetch, redirects included, runs under one timeout.

Failures raise `FetchError` with a stable code. Messages never repeat the
URL or the remote server's error text.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from urllib.parse import urljoin

import httpx

from ...config import settings
from .net_safety import Resolver, Target, check_url, resolve_public

MAX_REDIRECTS = 5
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_USER_AGENT = "QnA-course-materials-fetcher/1.0"


class FetchError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class FetchedPage:
    final_url: str
    data: bytes
    content_type: str


def _ip_url(target: Target, address: str) -> httpx.URL:
    host = f"[{address}]" if ":" in address else address
    return httpx.URL(f"{target.scheme}://{host}:{target.port}{target.path}")


async def _get(
    client: httpx.AsyncClient, target: Target, address: str, max_bytes: int
) -> tuple[httpx.Response, bytes | None]:
    """One request. Returns the response and, for a 200, the capped body."""
    request = client.build_request(
        "GET",
        _ip_url(target, address),
        headers={
            "Host": target.host_header,
            "User-Agent": _USER_AGENT,
            "Accept": "text/html",
        },
        extensions={"sni_hostname": target.host} if target.scheme == "https" else {},
    )
    response = await client.send(request, stream=True)
    try:
        if response.status_code != 200:
            return response, None
        media_type = (
            response.headers.get("content-type", "").split(";")[0].strip().lower()
        )
        if media_type != "text/html":
            raise FetchError("fetch_content_type")
        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > max_bytes:
            raise FetchError("fetch_too_large")
        chunks, total = [], 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise FetchError("fetch_too_large")
            chunks.append(chunk)
        return response, b"".join(chunks)
    finally:
        await response.aclose()


async def _fetch(
    url: str,
    resolver: Resolver | None,
    transport: httpx.AsyncBaseTransport | None,
    max_bytes: int,
) -> FetchedPage:
    async with httpx.AsyncClient(
        transport=transport, follow_redirects=False, trust_env=False, timeout=None
    ) as client:
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            target = check_url(current)
            [address, *_] = await resolve_public(target.host, target.port, resolver)
            try:
                response, body = await _get(client, target, address, max_bytes)
            except httpx.HTTPError:
                raise FetchError("fetch_connect") from None
            if body is not None:
                return FetchedPage(target.url, body, response.headers["content-type"])
            location = response.headers.get("location")
            if response.status_code not in _REDIRECTS or not location:
                raise FetchError("fetch_status")
            current = urljoin(target.url, location)
        raise FetchError("too_many_redirects")


async def fetch_page(
    url: str,
    *,
    resolver: Resolver | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    max_bytes: int | None = None,
    timeout: float | None = None,
) -> FetchedPage:
    """Fetch an HTML page. Raises UrlNotAllowed (net_safety) for a URL or
    redirect target that isn't allowed, FetchError for everything else."""
    try:
        async with asyncio.timeout(timeout or settings.FETCH_TIMEOUT_S):
            return await _fetch(
                url, resolver, transport, max_bytes or settings.FETCH_MAX_BYTES
            )
    except TimeoutError:
        raise FetchError("fetch_timeout") from None
