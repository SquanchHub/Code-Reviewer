"""
SSRF guard for fetching course web pages (docs/design-rag.md §8.2).

- `check_url`: http/https only, port 80 or 443, no `user:pass@`, a host, and
  no whitespace or control characters.
- `resolve_public`: resolve the host and reject it if **any** address isn't
  public. That covers private, loopback, link-local (169.254.169.254, the
  GCP metadata server), carrier-grade NAT, ULA, multicast, reserved and
  unspecified addresses, including IPv4-mapped IPv6 forms. Docker service
  names (mysql, redis, chroma, …) resolve to private addresses, so they are
  rejected too.

The caller connects to one of the returned addresses itself, never to the
hostname, so a second DNS lookup can't swap in another address (DNS
rebinding).
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

Resolver = Callable[[str, int], Awaitable[list[str]]]

_DEFAULT_PORTS = {"http": 80, "https": 443}
_ALLOWED_PORTS = frozenset({80, 443})
_UNSAFE_CHARS = re.compile(r"[\x00-\x20\x7f]")


class UrlNotAllowed(ValueError):
    """The URL or an address it resolves to is not allowed. The message is
    fixed text and never repeats the URL."""

    code = "url_not_allowed"

    def __init__(self) -> None:
        super().__init__("This URL is not allowed")


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str  # lowercased, no brackets
    port: int
    path: str  # path and query, at least "/"
    explicit_port: bool

    @property
    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}" if self.explicit_port else host

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.host_header}{self.path}"


def check_url(url: str) -> Target:
    if not url or _UNSAFE_CHARS.search(url):
        raise UrlNotAllowed()
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlNotAllowed() from None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not parts.hostname:
        raise UrlNotAllowed()
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UrlNotAllowed()
    if port is not None and port not in _ALLOWED_PORTS:
        raise UrlNotAllowed()
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return Target(
        scheme=scheme,
        host=parts.hostname.lower(),
        port=port or _DEFAULT_PORTS[scheme],
        path=path,
        explicit_port=port is not None,
    )


def is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    # Python 3.12.4+ already judges ::ffff:a.b.c.d by the IPv4 address
    # (CVE-2024-4032); unwrapping keeps older interpreters safe too.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        return []
    seen: list[str] = []
    for *_, sockaddr in infos:
        if sockaddr[0] not in seen:
            seen.append(sockaddr[0])
    return seen


async def resolve_public(
    host: str, port: int, resolver: Resolver | None = None
) -> list[str]:
    """The host's addresses, all of them public, or UrlNotAllowed. An IP
    literal is checked directly, without DNS."""
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        addresses = await (resolver or system_resolver)(host, port)
    if not addresses or not all(is_public(a) for a in addresses):
        raise UrlNotAllowed()
    return addresses
