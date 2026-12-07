"""TEST-ONLY FALLBACKS for interfaces other owners haven't merged yet. NOT production code.

  REMOVE when it lands:
  * V-4 (Vincent): ``app.mastery.recompute_mastery`` -> delete ``_install_mastery`` and assert
    on the real ``mastery`` rows instead of ``MASTERY_CALLS``.

``install()`` adds a fake module only when the real one can't be imported, so once V-4 merges
the real code is used and the tests that rely on the fake fail loudly until updated.

The fake follows the workplan §4.2 signature. (V-2's auth fallback is gone: tests sign in with a
real session cookie through ``tests/auth_helpers.py``.)
"""

from __future__ import annotations

import importlib
import sys
import types

from sqlalchemy.orm import Session

MASTERY_CALLS: list[tuple[int, int]] = []  # (user_id, repo_id) per recompute_mastery call
INSTALLED: list[str] = []


def _importable(name: str) -> bool:
    try:
        importlib.import_module(name)
    except ModuleNotFoundError:
        return False
    return True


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
    _install_mastery()
    return INSTALLED
