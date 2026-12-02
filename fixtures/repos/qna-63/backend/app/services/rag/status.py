"""
`GET /api/courses/{cid}/rag/status` (docs/design-rag.md §11). Staff only.

Pings Infinity, Chroma and Ollama concurrently, each with a ~2 s timeout, and
reports `up` / `down` per service. It reports what Infinity serves and what
Ollama has pulled, this course's profiles (ready / active), and the effective
result-affecting settings (`pipeline_env`), which is how §12's `_pipeline_env`
block in eval/configs.json is checked against a deployment.

It never returns service URLs, error text or credentials: a service that
fails for any reason is simply `down`.
"""

from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from ...config import settings
from . import profiles as profile_service
from .clients import chroma, infinity, ollama

STATUS_TIMEOUT_S = 2.0


async def _probe(call) -> tuple[bool, Any]:
    try:
        async with asyncio.timeout(STATUS_TIMEOUT_S):
            return True, await call()
    except Exception:  # any failure is "down"; the reason stays server-side
        return False, None


def pipeline_env() -> dict[str, Any]:
    return {
        "RAG_TOP_K": settings.RAG_TOP_K,
        "RAG_CONTEXT_MAX_SOURCES": settings.RAG_CONTEXT_MAX_SOURCES,
        "RAG_CONTEXT_MAX_TOKENS": settings.RAG_CONTEXT_MAX_TOKENS,
        "RAG_NUM_CTX": settings.RAG_NUM_CTX,
        "RAG_NUM_PREDICT": settings.RAG_NUM_PREDICT,
        "RAG_SEED": settings.RAG_SEED,
        "RAG_PAIR_MAX_TOKENS": settings.RAG_PAIR_MAX_TOKENS,
        # Every bound in the §10.3 / §6.5 budgets, in call order.
        "OLLAMA_TAGS_TIMEOUT_S": settings.OLLAMA_TAGS_TIMEOUT_S,
        "INFINITY_MODELS_TIMEOUT_S": settings.INFINITY_MODELS_TIMEOUT_S,
        "INFINITY_TIMEOUT_S": settings.INFINITY_TIMEOUT_S,
        "CHROMA_TIMEOUT_S": settings.CHROMA_TIMEOUT_S,
        "OLLAMA_TIMEOUT_S": settings.OLLAMA_TIMEOUT_S,
        "COMPARE_LIMITER_WAIT_S": settings.COMPARE_LIMITER_WAIT_S,
        "COMPARE_DEADLINE_S": settings.COMPARE_DEADLINE_S,
        "LIVE_OLLAMA_TIMEOUT_S": settings.LIVE_OLLAMA_TIMEOUT_S,
        "LIVE_LIMITER_WAIT_S": settings.LIVE_LIMITER_WAIT_S,
        "AI_ATTEMPT_TIMEOUT_S": settings.AI_ATTEMPT_TIMEOUT_S,
        # Keep-warm pings can overlap measured calls (§10.3, §19.1).
        "RAG_KEEPWARM_INTERVAL_S": settings.RAG_KEEPWARM_INTERVAL_S,
    }


async def service_status(db: AsyncSession, course_id: int) -> dict[str, Any]:
    (inf_up, served), (chroma_up, _), (oll_up, pulled) = await asyncio.gather(
        _probe(lambda: infinity.list_models(timeout=STATUS_TIMEOUT_S)),
        _probe(lambda: chroma.heartbeat(timeout=STATUS_TIMEOUT_S)),
        _probe(lambda: ollama.list_models(timeout=STATUS_TIMEOUT_S)),
    )
    course_profiles = await profile_service.list_profiles(db, course_id)
    active = await profile_service.active_profile_id(db, course_id)
    return {
        "infinity": "up" if inf_up else "down",
        "chroma": "up" if chroma_up else "down",
        "ollama": "up" if oll_up else "down",
        "served_embedding_models": sorted(served or []),
        "pulled_models": sorted(pulled or []),
        "profiles": [
            {
                "name": p.name,
                "ready": p.active_run_id is not None,
                "active": p.id == active,
            }
            for p in course_profiles
        ],
        "pipeline_env": pipeline_env(),
    }
