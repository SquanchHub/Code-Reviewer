"""The session token: an HS256 JWT in the httpOnly ``viva_session`` cookie, valid for 8 hours.

The token carries only the user id (``sub``), ``iat`` and ``exp``. Role and active state are
read from the database on every request, so a role change or deactivation applies at once.
No token is issued or accepted while ``JWT_SECRET`` is missing or shorter than 32 bytes.
"""

from datetime import UTC, datetime, timedelta

import jwt

from app.config import get_settings

COOKIE_NAME = "viva_session"
TOKEN_TTL = timedelta(hours=8)
ALGORITHM = "HS256"
MIN_SECRET_BYTES = 32


class AuthNotConfigured(RuntimeError):
    """JWT_SECRET is missing or too short."""


def _secret() -> str:
    secret = get_settings().JWT_SECRET
    if len(secret.encode("utf-8")) < MIN_SECRET_BYTES:
        raise AuthNotConfigured(f"JWT_SECRET must be at least {MIN_SECRET_BYTES} bytes")
    return secret


def issue_token(user_id: int) -> str:
    now = datetime.now(UTC)
    claims = {"sub": str(user_id), "iat": now, "exp": now + TOKEN_TTL}
    return jwt.encode(claims, _secret(), algorithm=ALGORITHM)


def decode_token(token: str) -> int | None:
    """The user id in a valid, unexpired token signed with our secret; otherwise None."""
    secret = _secret()
    try:
        claims = jwt.decode(
            token, secret, algorithms=[ALGORITHM], options={"require": ["sub", "iat", "exp"]}
        )
    except jwt.InvalidTokenError:
        return None
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.isdigit():
        return None
    return int(sub)
