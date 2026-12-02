"""
Startup timing invariants in app/config.py (docs/design-rag.md §6.5, §6.8, §10.3).

The backend must refuse to start when an override breaks one of them.

Run with:
    cd tests/unit && pytest test_rag_config.py -v
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import QUERY_PATH_LOCAL_S, Settings


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_defaults_match_the_design_and_satisfy_every_invariant():
    s = _settings()
    assert s.OLLAMA_URL == "http://ollama:11434"
    assert s.RAG_DEFAULT_GENERATION_MODEL == "qwen2.5:1.5b"
    assert s.RAG_DEFAULT_SYSTEM_PROMPT == (
        "Only use the information provided in the tagged context to answer "
        "questions. If the context does not contain enough information to "
        "answer, say so rather than guessing."
    )
    assert (s.RAG_NUM_CTX, s.RAG_NUM_PREDICT, s.RAG_SEED) == (4096, 300, 42)
    # The MiniLM baseline threshold, calibrated on the eval set (§12, §17.1).
    assert s.RAG_DEFAULT_THRESHOLD == 0.40
    # §10.3: every sequential call, 3 + 2 + 25 + 5 + 50 + 85 = 170, plus 3 s
    # of local work = 173 <= 175 < 180
    assert (
        s.OLLAMA_TAGS_TIMEOUT_S
        + s.INFINITY_MODELS_TIMEOUT_S
        + s.INFINITY_TIMEOUT_S
        + s.CHROMA_TIMEOUT_S
        + s.COMPARE_LIMITER_WAIT_S
        + s.OLLAMA_TIMEOUT_S
    ) == 170
    assert QUERY_PATH_LOCAL_S == 3
    assert s.COMPARE_DEADLINE_S == 175
    # The query embedding covers a cold gte-Qwen2 (18.8 s on the VM) and live
    # generation the slowest qwen2.5:1.5b call seen there (36.1 s); the limiter
    # keeps its 10 s margin (§6.8, §10.3, §17.1).
    assert (
        s.INFINITY_TIMEOUT_S,
        s.COMPARE_LIMITER_WAIT_S,
        s.LIVE_OLLAMA_TIMEOUT_S,
        s.OLLAMA_TIMEOUT_S,
    ) == (25, 50, 40, 85)


@pytest.mark.parametrize(
    ("overrides", "names"),
    [
        # §6.8: 50 < 45 + 10, so the compare margin no longer covers cancellation
        ({"LIVE_OLLAMA_TIMEOUT_S": 45}, "COMPARE_LIMITER_WAIT_S"),
        # §10.3: 3 + 2 + 25 + 5 + 50 + 100 + 3 = 188 > 175
        ({"OLLAMA_TIMEOUT_S": 100}, "COMPARE_DEADLINE_S"),
        # §10.3, T6 review: the model listing counts too; 3 + 10 + 25 + 5 + 50 + 85 + 3 = 181 > 175
        ({"INFINITY_MODELS_TIMEOUT_S": 10}, "COMPARE_DEADLINE_S"),
        # ...and so does the tags check: 8 + 2 + 25 + 5 + 50 + 85 + 3 = 178 > 175
        ({"OLLAMA_TAGS_TIMEOUT_S": 8}, "COMPARE_DEADLINE_S"),
        # §10.3: the deadline must stay below the harness's 180 s
        ({"COMPARE_DEADLINE_S": 180}, "COMPARE_DEADLINE_S"),
        # §6.5: 3 + 2 + 25 + 5 + 120 + 40 + 10 = 205 > 190
        (
            {"AI_ATTEMPT_TIMEOUT_S": 190, "AI_ATTEMPT_LEASE_S": 300},
            "AI_ATTEMPT_TIMEOUT_S",
        ),
        # §6.5: 240 + 2 * 10 + 30 = 290 > 280
        ({"AI_ATTEMPT_LEASE_S": 280}, "AI_ATTEMPT_LEASE_S"),
    ],
    ids=["cancel-margin", "compare-sum", "models-listing", "tags-check", "harness-limit",
         "attempt", "lease"],  # fmt: skip
)
def test_broken_timing_override_refuses_to_start(overrides, names):
    with pytest.raises(ValidationError) as info:
        _settings(**overrides)
    assert names in str(info.value)


@pytest.mark.parametrize(
    ("raw", "expected"), [("", None), ("auto", None), ("true", True), ("false", False)]
)
def test_cookie_secure_setting_accepts_empty_and_auto(monkeypatch, raw, expected):
    # .env.template ships `FILE_VIEW_COOKIE_SECURE=`; that must not stop startup.
    monkeypatch.setenv("FILE_VIEW_COOKIE_SECURE", raw)
    assert _settings().FILE_VIEW_COOKIE_SECURE is expected


def test_override_that_keeps_the_invariants_is_accepted():
    # M13 or M8 may lower these; that must not trip the startup checks.
    s = _settings(LIVE_OLLAMA_TIMEOUT_S=35, RAG_NUM_PREDICT=200)
    assert s.LIVE_OLLAMA_TIMEOUT_S == 35
