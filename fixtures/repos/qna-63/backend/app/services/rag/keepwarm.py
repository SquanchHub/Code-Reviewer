"""
Keep-warm for Infinity's embedding models (docs/design-rag.md §10.3, v0.13).

A cold query embedding can't be budgeted for. On the VM the first gte-Qwen2
call took 18.8 s after idle and 12.5 s after 1.7 h idle, but more than the
25 s `INFINITY_TIMEOUT_S` right after the backend was recreated, with only
15 minutes of idle (§17.1). How cold a model gets isn't predictable from idle
time, and the compare budget has no room for a bound that would cover it.

So the cold cost is paid here, outside any request: once at startup, then
every `RAG_KEEPWARM_INTERVAL_S`, each model Infinity serves that hasn't
embedded anything for that long embeds one short text, under
`RAG_KEEPWARM_TIMEOUT_S` rather than the query bound. A model with an embed
in flight when the pass reaches it, or one used within the interval, is
skipped, so there is at most one ping per idle model per interval. That
narrows overlaps without preventing them: a query can start while its model's
ping runs, and a ping can overlap another call's embed or generation, adding
to machine-wide CPU (a §19.1 limitation). Each ping is logged
(`infinity_keepwarm`) so overlaps can be identified, not undone.
A failure is logged and the model is tried again at the next pass.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable

import structlog

from ...config import settings
from .clients import infinity

logger = structlog.get_logger()

WARM_TEXT = "keep-warm"


async def warm_once() -> list[str]:
    """Ping every served model idle for an interval; returns those warmed."""
    interval = settings.RAG_KEEPWARM_INTERVAL_S
    models = await infinity.list_models(timeout=settings.INFINITY_MODELS_TIMEOUT_S)
    warmed: list[str] = []
    for model in sorted(models):
        # Busy or recently used: it's warm, and a ping would only add load.
        if infinity.in_flight(model):
            continue
        last = infinity.last_embedded(model)
        if last is not None and time.monotonic() - last < interval:
            continue
        started = time.monotonic()
        try:
            await infinity.embed(
                model, [WARM_TEXT], timeout=settings.RAG_KEEPWARM_TIMEOUT_S
            )
        except infinity.InfinityError as exc:
            logger.warning(
                "infinity_keepwarm_failed",
                model=model,
                error=str(exc),
                ms=round((time.monotonic() - started) * 1000),
            )
            continue
        logger.info(
            "infinity_keepwarm",
            model=model,
            ms=round((time.monotonic() - started) * 1000),
        )
        warmed.append(model)
    return warmed


async def keepwarm_loop(
    interval_s: float | None = None,
    warm: Callable[[], Awaitable[list[str]]] = warm_once,
) -> None:
    """Runs until cancelled (lifespan shutdown); returns at once if disabled."""
    interval = settings.RAG_KEEPWARM_INTERVAL_S if interval_s is None else interval_s
    if interval <= 0:
        return
    while True:
        try:
            await warm()
        except infinity.InfinityError as exc:
            # Infinity down (the model listing failed): try again next pass.
            logger.warning("infinity_keepwarm_pass_failed", error=str(exc))
        except Exception:
            logger.exception("infinity_keepwarm_pass_failed")
        await asyncio.sleep(interval)
