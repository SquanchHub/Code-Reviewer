"""FastAPI dependencies for every router (workplan §4.2; spec "Roles and access control").

- ``current_user``: the signed-in, active user, from the ``viva_session`` cookie; 401 otherwise.
- ``require_role(*roles)``: ``current_user`` with one of those roles; 403 otherwise.
- ``get_owned_repo`` / ``get_owned_session`` / ``get_owned_answer``: the row, only if it belongs
  to the caller; 404 otherwise (also for admins and instructors: admin never reads student work,
  and instructors see disputed answers only through the anonymized instructor routes).
"""

from collections.abc import Callable

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.errors import forbidden, not_configured, not_found, not_signed_in
from app.auth.jwt import COOKIE_NAME, AuthNotConfigured, decode_token
from app.db import get_db
from app.models import Answer, Repo, ReviewSession, Role, User


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        raise not_signed_in()
    try:
        user_id = decode_token(token)
    except AuthNotConfigured:
        raise not_configured() from None
    user = db.get(User, user_id) if user_id is not None else None
    if user is None or not user.active:
        raise not_signed_in()
    return user


def require_role(*roles: str) -> Callable[..., User]:
    """``Depends(require_role("instructor"))`` -> the caller, if their role is one of ``roles``."""
    if not roles:
        raise ValueError("require_role needs at least one role")
    allowed = {Role(r) for r in roles}  # ValueError on a typo, at import time

    def dependency(user: User = Depends(current_user)) -> User:
        if user.role not in allowed:
            raise forbidden()
        return user

    return dependency


def get_owned_repo(
    repo_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Repo:
    repo = db.get(Repo, repo_id)
    if repo is None or repo.owner_id != user.id:
        raise not_found()
    return repo


def get_owned_session(
    sid: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> ReviewSession:
    session = db.scalar(
        select(ReviewSession)
        .join(Repo, Repo.id == ReviewSession.repo_id)
        .where(ReviewSession.id == sid, ReviewSession.user_id == user.id, Repo.owner_id == user.id)
    )
    if session is None:
        raise not_found()
    return session


def get_owned_answer(
    aid: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Answer:
    answer = db.scalar(
        select(Answer)
        .join(ReviewSession, ReviewSession.id == Answer.session_id)
        .join(Repo, Repo.id == ReviewSession.repo_id)
        .where(Answer.id == aid, ReviewSession.user_id == user.id, Repo.owner_id == user.id)
    )
    if answer is None:
        raise not_found()
    return answer
