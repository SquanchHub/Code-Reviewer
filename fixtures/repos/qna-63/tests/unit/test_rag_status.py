"""
GET …/rag/status (docs/design-rag.md §11).

The three service clients are stubbed. Checks the contract's keys, up/down
per service, the ~2 s bound, that no URL, error text or credential appears in
the response, and that only effective staff can call it.

Run with:
    cd tests/unit && pytest test_rag_status.py -v
"""

from __future__ import annotations

import asyncio
import json
import pathlib
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.common.dependencies import get_current_user
from app.common.exceptions import register_exception_handlers
from app.config import Settings, settings
from app.database import get_db
from app.routers import rag as rag_router
from app.services.rag import status as status_service

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
CONFIGS = pathlib.Path(__file__).parents[2] / "eval/configs.json"


@pytest.fixture
def services(monkeypatch):
    state = SimpleNamespace(
        infinity=[MINILM], chroma=True, ollama=["qwen2.5:3b", "qwen2.5:1.5b"]
    )

    def stub(value_name, result):
        async def call(*, timeout):
            value = getattr(state, value_name)
            if isinstance(value, Exception):
                raise value
            if value == "hang":
                await asyncio.sleep(10)
            return result(value)

        return call

    monkeypatch.setattr(status_service.infinity, "list_models", stub("infinity", list))
    monkeypatch.setattr(
        status_service.chroma, "heartbeat", stub("chroma", lambda v: None)
    )
    monkeypatch.setattr(status_service.ollama, "list_models", stub("ollama", list))

    async def list_profiles(db, course_id):
        return [SimpleNamespace(id=1, name="sliding-window", active_run_id=11),
                SimpleNamespace(id=2, name="type-tailored", active_run_id=None)]  # fmt: skip

    async def active_profile_id(db, course_id):
        return 1

    monkeypatch.setattr(status_service.profile_service, "list_profiles", list_profiles)
    monkeypatch.setattr(
        status_service.profile_service, "active_profile_id", active_profile_id
    )
    return state


async def test_contract_when_everything_is_up(services):
    out = await status_service.service_status(None, 3)
    assert set(out) == {"infinity", "chroma", "ollama", "served_embedding_models", "pulled_models",
                        "profiles", "pipeline_env"}  # fmt: skip
    assert (out["infinity"], out["chroma"], out["ollama"]) == ("up", "up", "up")
    assert out["served_embedding_models"] == [MINILM]
    assert out["pulled_models"] == ["qwen2.5:1.5b", "qwen2.5:3b"]
    assert out["profiles"] == [
        {"name": "sliding-window", "ready": True, "active": True},
        {"name": "type-tailored", "ready": False, "active": False},
    ]
    env = out["pipeline_env"]
    for key in ("RAG_TOP_K", "RAG_CONTEXT_MAX_SOURCES", "RAG_CONTEXT_MAX_TOKENS", "RAG_NUM_CTX",
                "RAG_NUM_PREDICT", "RAG_SEED", "RAG_PAIR_MAX_TOKENS", "OLLAMA_TAGS_TIMEOUT_S",
                "INFINITY_MODELS_TIMEOUT_S", "INFINITY_TIMEOUT_S", "CHROMA_TIMEOUT_S",
                "OLLAMA_TIMEOUT_S", "COMPARE_LIMITER_WAIT_S", "COMPARE_DEADLINE_S",
                "LIVE_OLLAMA_TIMEOUT_S", "LIVE_LIMITER_WAIT_S", "AI_ATTEMPT_TIMEOUT_S",
                "RAG_KEEPWARM_INTERVAL_S"):  # fmt: skip
        assert env[key] == getattr(settings, key)


def test_eval_configs_pipeline_env_matches_the_defaults(monkeypatch):
    """§12, §16 step 10: eval/configs.json `_pipeline_env` must equal what a
    deployment with no overrides reports, so a default change that isn't
    copied there fails here rather than at the harness run."""
    monkeypatch.setattr(status_service, "settings", Settings(_env_file=None))
    assert (
        json.loads(CONFIGS.read_text())["_pipeline_env"]
        == status_service.pipeline_env()
    )


async def test_failures_are_down_without_any_detail(services, monkeypatch):
    secret = "<PLACEHOLDER>"
    services.infinity = RuntimeError(secret)
    services.chroma = "hang"  # past the 2 s bound
    services.ollama = ConnectionError(secret)
    monkeypatch.setattr(status_service, "STATUS_TIMEOUT_S", 0.1)
    out = await status_service.service_status(None, 3)
    assert (out["infinity"], out["chroma"], out["ollama"]) == ("down", "down", "down")
    assert out["served_embedding_models"] == [] and out["pulled_models"] == []
    text = json.dumps(out)
    for leak in ("http", "11434", "7997", "8000", "hunter2", "refused", settings.OLLAMA_URL,
                 settings.INFINITY_URL, settings.CHROMA_URL):  # fmt: skip
        assert leak not in text


ADMIN = SimpleNamespace(
    id="u-admin", display_name="Admin", username="admin", netid=None, role="ADMIN"
)


@pytest.fixture
def client(services, monkeypatch):
    async def get_course(db, course_id):
        return SimpleNamespace(id=course_id)

    monkeypatch.setattr(rag_router.qa_service, "get_course", get_course)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(rag_router.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: ADMIN
    app.dependency_overrides[get_db] = lambda: None
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_route_is_staff_only_by_effective_role(client):
    async with client:
        staff = await client.get("/api/courses/3/rag/status")
        as_student = await client.get(
            "/api/courses/3/rag/status", headers={"X-App-Surface": "student"}
        )
    assert staff.status_code == 200 and staff.json()["ollama"] == "up"
    assert as_student.status_code == 403
    assert "infinity" not in as_student.text and "pipeline_env" not in as_student.text
