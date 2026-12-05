"""TEST-ONLY FALLBACKS for interfaces other owners haven't merged yet. NOT production code.

  REMOVE when they land:
  * V-2 (Vincent): ``app.auth.deps`` (current_user, get_owned_repo / get_owned_session /
    get_owned_answer) -> delete ``_install_auth`` and switch the session tests to
    ``conftest.client_as(username)``.
  * V-4 (Vincent): ``app.mastery.recompute_mastery`` -> delete ``_install_mastery`` and assert
    on the real ``mastery`` rows instead of ``MASTERY_CALLS``.

``install()`` adds a fake module only when the real one can't be imported, so once V-2 / V-4
merge the real code is used and the tests that rely on the fakes fail loudly until updated.

The fakes follow the workplan §4.2 signatures. Auth is a plain ``X-Test-User: <username>``
header, which exists only here: no cookie, no JWT, nothing a real deployment could use.
Ownership checks return 404 for anything that isn't the caller's, as the spec requires.
"""

from __future__ import annotations

import importlib
import sys
import types

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Answer, Repo, ReviewSession, User

MASTERY_CALLS: list[tuple[int, int]] = []  # (user_id, repo_id) per recompute_mastery call
INSTALLED: list[str] = []


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
    except ModuleNotFoundError:
        return False
    return True


# --- V-2 stand-in ----------------------------------------------------------------------------


def current_user(
    x_test_user: str | None = Header(default=None), db: Session = Depends(get_db)
) -> User:
    user = db.scalar(select(User).where(User.username == x_test_user)) if x_test_user else None
    if user is None or not user.active:
        raise HTTPException(status_code=401, detail="Not signed in (test fallback)")
    return user


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="Not found")


def get_owned_repo(
    repo_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Repo:
    repo = db.get(Repo, repo_id)
    if repo is None or repo.owner_id != user.id:
        raise _not_found()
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
        raise _not_found()
    return session


def get_owned_answer(
    aid: int, user: User = Depends(current_user), db: Session = Depends(get_db)
) -> Answer:
    answer = db.scalar(
        select(Answer)
        .join(ReviewSession, ReviewSession.id == Answer.session_id)
        .where(Answer.id == aid, ReviewSession.user_id == user.id)
    )
    if answer is None:
        raise _not_found()
    return answer


def _install_auth() -> None:
    if _importable("app.auth.deps"):
        return
    package = sys.modules.get("app.auth") or types.ModuleType("app.auth")
    package.__path__ = []  # a package, so "app.auth.deps" resolves
    deps = types.ModuleType("app.auth.deps")
    deps.__doc__ = "TEST-ONLY fallback for V-2 (tests/fallbacks.py)."
    for fn in (current_user, get_owned_repo, get_owned_session, get_owned_answer):
        setattr(deps, fn.__name__, fn)
    package.deps = deps
    sys.modules["app.auth"] = package
    sys.modules["app.auth.deps"] = deps
    INSTALLED.append("app.auth.deps")


# --- V-4 stand-in ----------------------------------------------------------------------------


def recompute_mastery(db: Session, user_id: int, repo_id: int) -> None:
    MASTERY_CALLS.append((user_id, repo_id))


def _install_mastery() -> None:
    if _importable("app.mastery"):
        return
    mastery = types.ModuleType("app.mastery")
    mastery.__doc__ = "TEST-ONLY fallback for V-4 (tests/fallbacks.py)."
    mastery.recompute_mastery = recompute_mastery
    sys.modules["app.mastery"] = mastery
    INSTALLED.append("app.mastery")


def install() -> list[str]:
    """Install whichever fallbacks are needed; returns the module names faked."""
    _install_auth()
    _install_mastery()
    return INSTALLED
