"""Auth errors with the shared ``{"detail", "code"}`` body (workplan §4.4).

``AuthError`` is an ``HTTPException``, so an app without ``install_error_handler`` (some router
tests build their own) still answers with the right status, just without ``code``.
"""

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse


class AuthError(HTTPException):
    def __init__(self, status_code: int, code: str, detail: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


def not_signed_in() -> AuthError:
    return AuthError(401, "not_signed_in", "Please sign in.")


def forbidden() -> AuthError:
    return AuthError(403, "forbidden", "You don't have access to this page.")


def not_found() -> AuthError:
    # 404, not 403: never confirm that another user's repo, session or answer exists.
    return AuthError(404, "not_found", "Not found.")


def not_configured() -> AuthError:
    return AuthError(503, "auth_not_configured", "Sign-in is not configured on this server.")


async def _handle(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AuthError)
    return JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail, "code": exc.code}
    )


def install_error_handler(app: FastAPI) -> None:
    app.add_exception_handler(AuthError, _handle)
