from collections.abc import Sequence
from typing import Any

import structlog
from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = structlog.get_logger()


class QnaError(Exception):
    """Base application error."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        self.code = code
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class NotFoundError(QnaError):
    def __init__(self, message: str = "Resource not found"):
        super().__init__("NOT_FOUND", message, status.HTTP_404_NOT_FOUND)


class ForbiddenError(QnaError):
    def __init__(self, message: str = "Forbidden"):
        super().__init__("FORBIDDEN", message, status.HTTP_403_FORBIDDEN)


class UnauthorizedError(QnaError):
    def __init__(self, message: str = "Unauthorized"):
        super().__init__("UNAUTHORIZED", message, status.HTTP_401_UNAUTHORIZED)


class ConflictError(QnaError):
    def __init__(self, message: str = "Conflict"):
        super().__init__("CONFLICT", message, status.HTTP_409_CONFLICT)


class PayloadTooLargeError(QnaError):
    def __init__(self, message: str = "Payload too large"):
        super().__init__(
            "PAYLOAD_TOO_LARGE", message, status.HTTP_413_REQUEST_ENTITY_TOO_LARGE
        )


# Validation errors go into both the log and the 422 body, so nothing the
# client sent may pass through (docs/design-rag.md §4). Pydantic's `input`
# is never emitted. `msg` and `ctx` are kept only for built-in types whose
# text comes from the schema; every other type, including unknown future
# ones, fails closed to a fixed message.
_SCHEMA_TEXT_TYPES = frozenset(
    {
        "missing",
        "extra_forbidden",
        "string_type",
        "string_too_short",
        "string_too_long",
        "string_pattern_mismatch",
        "int_parsing",
        "int_type",
        "bool_parsing",
        "json_invalid",
        "list_type",
        "too_short",
        "too_long",
        "greater_than_equal",
        "less_than_equal",
        # PydanticCustomError raised by LoginRequest.check_credentials
        "credentials_required",
    }
)
_SCHEMA_CTX_KEYS = frozenset(
    {"min_length", "max_length", "pattern", "ge", "le", "gt", "lt"}
)


def redact_validation_errors(errors: Sequence[Any]) -> list[dict[str, Any]]:
    redacted = []
    for err in errors:
        error_type = str(err.get("type", ""))
        loc = list(err.get("loc", ()))
        # The only place a user-supplied key reaches `loc`: no request schema
        # has a dict field. A future dict field must extend this rule.
        if error_type == "extra_forbidden" and loc:
            loc[-1] = "<extra>"
        entry: dict[str, Any] = {"type": error_type, "loc": loc}
        if error_type in _SCHEMA_TEXT_TYPES:
            entry["msg"] = str(err.get("msg", ""))
            ctx = {
                k: v for k, v in (err.get("ctx") or {}).items() if k in _SCHEMA_CTX_KEYS
            }
            if ctx:
                entry["ctx"] = jsonable_encoder(ctx)
        else:
            entry["msg"] = "Invalid value"
        redacted.append(entry)
    return redacted


def register_exception_handlers(app: FastAPI) -> None:
    # Errors log the path only, never the query string: the file viewer's URL
    # carries a single-use ticket there (design-rag.md §9.4).
    @app.exception_handler(QnaError)
    async def qna_error_handler(request: Request, exc: QnaError) -> JSONResponse:
        logger.warning(
            "app_error", code=exc.code, message=exc.message, path=request.url.path
        )
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": exc.code, "message": exc.message},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = redact_validation_errors(exc.errors())
        logger.warning("validation_error", errors=errors, path=request.url.path)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"error": "VALIDATION_ERROR", "detail": errors},
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.error("unhandled_error", exc_info=exc, path=request.url.path)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": "INTERNAL_ERROR",
                "message": "An unexpected error occurred",
            },
        )
