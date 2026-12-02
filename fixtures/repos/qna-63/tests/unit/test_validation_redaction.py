"""
Unit tests for validation-error redaction (docs/design-rag.md §4, finding F1).

422 responses and the `validation_error` log line must never carry what the
client sent: no `input`, no user-supplied extra key names in `loc`, and no
`msg`/`ctx` text outside an allowlist of Pydantic types whose text comes
from the schema. Each test sends a dummy secret and asserts it appears in
neither the response body nor the captured structlog output.

Uses a minimal app with the real schemas and the real exception handlers,
so no auth, database or Docker stack is involved.

Run with:
    cd tests/unit && pytest test_validation_redaction.py -v
"""

from __future__ import annotations

import json

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, ConfigDict, Field, field_validator
from structlog.testing import capture_logs

from app.common.exceptions import register_exception_handlers
from app.schemas.admin import UserCreate, UserUpdate
from app.schemas.auth import LoginRequest

DUMMY = "dummy-SECRET-7f3a"


class Probe(BaseModel):
    """Fields that trigger every allowlisted error type."""

    model_config = ConfigDict(extra="forbid")

    s: str | None = Field(None, min_length=2, max_length=40, pattern=r"^[a-z]+$")
    i: int | None = Field(None, ge=1, le=5)
    b: bool | None = None
    items: list[int] | None = Field(None, min_length=1, max_length=2)
    required: str


class ValueErrorProbe(BaseModel):
    note: str

    @field_validator("note")
    @classmethod
    def reject(cls, v: str) -> str:
        raise ValueError(f"bad note {v}")


def _app() -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)

    @app.post("/login")
    async def login(body: LoginRequest):
        return {}

    @app.post("/users")
    async def create_user(body: UserCreate):
        return {}

    @app.patch("/users")
    async def update_user(body: UserUpdate):
        return {}

    @app.post("/probe")
    async def probe(body: Probe):
        return {}

    @app.post("/value-error")
    async def value_error(body: ValueErrorProbe):
        return {}

    return app


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=_app()), base_url="http://test"
    ) as ac:
        yield ac


async def _post_422(client, method: str, path: str, **kwargs) -> tuple[list, str]:
    """Send a request expected to fail validation; return (detail, all log text)."""
    with capture_logs() as logs:
        resp = await client.request(method, path, **kwargs)
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"] == "VALIDATION_ERROR"
    log_text = json.dumps(logs, default=str)
    assert DUMMY not in resp.text
    assert DUMMY not in log_text
    for entry in body["detail"]:
        assert "input" not in entry
        assert set(entry) <= {"type", "loc", "msg", "ctx"}
    for event in logs:
        for entry in event.get("errors", []):
            assert "input" not in entry
    return body["detail"], log_text


VALID_USER = {"username": "jsmith", "display_name": "J Smith"}


# ---------------------------------------------------------------------------
# The seven dummy-secret cases from §4
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "method,path,payload",
    [
        ("POST", "/users", {**VALID_USER, "password": DUMMY[:5]}),
        ("POST", "/users", {**VALID_USER, "password": DUMMY * 10}),
        ("PATCH", "/users", {"password": DUMMY[:5]}),
        ("PATCH", "/users", {"password": DUMMY * 10}),
    ],
    ids=["create-short", "create-long", "update-short", "update-long"],
)
async def test_password_length_errors_are_redacted(client, method, path, payload):
    # The short cases use a prefix of DUMMY, which is still a substring check
    # target; assert on it directly.
    secret = payload["password"]
    with capture_logs() as logs:
        resp = await client.request(method, path, json=payload)
    assert resp.status_code == 422
    assert secret not in resp.text
    assert secret not in json.dumps(logs, default=str)
    [entry] = resp.json()["detail"]
    assert entry["type"] in {"string_too_short", "string_too_long"}
    assert entry["loc"] == ["body", "password"]
    assert "input" not in entry


async def test_login_password_without_username_is_redacted(client):
    detail, _ = await _post_422(client, "POST", "/login", json={"password": DUMMY})
    [entry] = detail
    assert entry["type"] == "credentials_required"
    assert entry["msg"] == "Provide username+password or netid (dev only)"


async def test_login_misspelled_extra_field_is_redacted(client):
    detail, log_text = await _post_422(
        client,
        "POST",
        "/login",
        json={"username": "jsmith", "pasword": DUMMY},
    )
    extra = [e for e in detail if e["type"] == "extra_forbidden"]
    assert extra and extra[0]["loc"] == ["body", "<extra>"]
    assert "pasword" not in json.dumps(detail)
    assert "pasword" not in log_text


async def test_login_non_string_password_is_redacted(client):
    detail, _ = await _post_422(
        client,
        "POST",
        "/login",
        json={"username": "jsmith", "password": {"value": DUMMY}},
    )
    assert any(e["type"] == "string_type" for e in detail)


# ---------------------------------------------------------------------------
# Every allowlisted type keeps its schema-derived msg and filtered ctx
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload,expected_type,expected_ctx",
    [
        ({}, "missing", None),
        ({"required": "x", DUMMY: 1}, "extra_forbidden", None),
        ({"required": "x", "s": 7}, "string_type", None),
        ({"required": "x", "s": "a"}, "string_too_short", {"min_length": 2}),
        ({"required": "x", "s": "a" * 41}, "string_too_long", {"max_length": 40}),
        (
            {"required": "x", "s": DUMMY},
            "string_pattern_mismatch",
            {"pattern": "^[a-z]+$"},
        ),
        ({"required": "x", "i": DUMMY}, "int_parsing", None),
        ({"required": "x", "i": [1]}, "int_type", None),
        ({"required": "x", "i": 0}, "greater_than_equal", {"ge": 1}),
        ({"required": "x", "i": 6}, "less_than_equal", {"le": 5}),
        ({"required": "x", "b": DUMMY}, "bool_parsing", None),
        ({"required": "x", "items": DUMMY}, "list_type", None),
        ({"required": "x", "items": []}, "too_short", None),
        ({"required": "x", "items": [1, 2, 3]}, "too_long", None),
    ],
)
async def test_allowlisted_types_keep_msg_and_safe_ctx(
    client, payload, expected_type, expected_ctx
):
    detail, _ = await _post_422(client, "POST", "/probe", json=payload)
    [entry] = [e for e in detail if e["type"] == expected_type]
    assert entry["msg"] and entry["msg"] != "Invalid value"
    if expected_ctx is None:
        assert set(entry.get("ctx", {})) <= {
            "min_length",
            "max_length",
            "pattern",
            "ge",
            "le",
            "gt",
            "lt",
        }
    else:
        assert entry["ctx"] == expected_ctx


async def test_json_invalid_is_allowlisted_without_raw_error(client):
    detail, _ = await _post_422(
        client,
        "POST",
        "/probe",
        content=b'{"required": "' + DUMMY.encode() + b'",',
        headers={"Content-Type": "application/json"},
    )
    [entry] = detail
    assert entry["type"] == "json_invalid"
    assert "ctx" not in entry


# ---------------------------------------------------------------------------
# Everything else fails closed
# ---------------------------------------------------------------------------


async def test_value_error_fails_closed(client):
    detail, _ = await _post_422(client, "POST", "/value-error", json={"note": DUMMY})
    [entry] = detail
    assert entry["type"] == "value_error"
    assert entry["msg"] == "Invalid value"
    assert "ctx" not in entry


async def test_email_error_fails_closed(client):
    detail, _ = await _post_422(
        client,
        "POST",
        "/users",
        json={**VALID_USER, "password": "<PLACEHOLDER>", "email": f"{DUMMY}@@x"},
    )
    [entry] = detail
    assert entry["loc"] == ["body", "email"]
    assert entry["msg"] == "Invalid value"
    assert "ctx" not in entry
