"""bcrypt password hashing. Used by sign-in, the seed script (V-3) and admin user creation (V-7).

bcrypt only reads the first 72 bytes of a password, so ``hash_password`` refuses longer ones
instead of silently truncating them, and ``verify_password`` treats them as wrong.
"""

import bcrypt

BCRYPT_ROUNDS = 12  # tests lower this (conftest) to stay fast
MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")
    if not raw:
        raise ValueError("password must not be empty")
    if len(raw) > MAX_PASSWORD_BYTES:
        raise ValueError(f"password must be at most {MAX_PASSWORD_BYTES} bytes")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    raw = password.encode("utf-8")
    if not raw or len(raw) > MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, password_hash.encode("ascii"))
    except ValueError:  # not a bcrypt hash
        return False


_dummy_hash: str | None = None


def burn_a_check(password: str) -> None:
    """Spend the same time as a real check, so an unknown username isn't faster than a wrong
    password (no username enumeration by timing)."""
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("dummy-password-for-timing")
    verify_password(password, _dummy_hash)
