"""POST /auth/login and /auth/logout (V-2; spec "API").

Login checks the bcrypt hash and sets the session JWT in an httpOnly, SameSite=Lax cookie
(``Secure`` from ``COOKIE_SECURE``) for 8 hours, and answers with the ``GET /me`` body. A wrong
password, an unknown username and a deactivated account get the same 401, in about the same
time.
"""

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import passwords
from app.auth.deps import current_user
from app.auth.errors import AuthError, not_configured
from app.auth.jwt import COOKIE_NAME, TOKEN_TTL, AuthNotConfigured, issue_token
from app.config import get_settings
from app.db import get_db
from app.models import User
from app.routers.me import me_body

router = APIRouter(prefix="/auth", tags=["auth"])


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)


def _invalid() -> AuthError:
    return AuthError(401, "invalid_credentials", "Wrong username or password.")


@router.post("/login")
def login(body: LoginBody, response: Response, db: Session = Depends(get_db)) -> dict:
    user = db.scalar(select(User).where(User.username == body.username))
    if user is None:
        passwords.burn_a_check(body.password)
        raise _invalid()
    # SQLite and MySQL's default collation compare case-insensitively; usernames don't.
    if user.username != body.username:
        passwords.burn_a_check(body.password)
        raise _invalid()
    if not passwords.verify_password(body.password, user.password_hash) or not user.active:
        raise _invalid()
    try:
        token = issue_token(user.id)
    except AuthNotConfigured:
        raise not_configured() from None
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(TOKEN_TTL.total_seconds()),
        path="/",
        httponly=True,
        samesite="lax",
        secure=get_settings().COOKIE_SECURE,
    )
    return me_body(db, user)


@router.post("/logout", status_code=204)
def logout(response: Response, user: User = Depends(current_user)) -> None:
    response.delete_cookie(
        COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=get_settings().COOKIE_SECURE,
    )
