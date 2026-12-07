"""Test helpers for signing requests in as a user with a real session cookie (V-2).

Used by ``conftest.client_as`` and by router tests that build their own FastAPI app: they pass
``cookie_header(user)`` as request headers. The token is issued by the production code
(``app.auth.jwt.issue_token``), so tests go through the same ``current_user`` path as the browser.
"""

from __future__ import annotations

from app.auth.jwt import COOKIE_NAME, issue_token
from app.models import User


def cookie_header(user: User) -> dict[str, str]:
    """Headers that carry ``user``'s session cookie."""
    return {"Cookie": f"{COOKIE_NAME}={issue_token(user.id)}"}
