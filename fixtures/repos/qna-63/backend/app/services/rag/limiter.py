"""
Process-wide heavy-work limiter (docs/design-rag.md §6.8).

One slot. Ollama on the VM's 4 vCPUs effectively runs one generation at a
time and Infinity competes for the same CPUs, so only one heavy operation runs
at once. Waiters are served by priority class (lower value first), then FIFO
within a class:

- COMPARE: `/rag/compare` generation, so a grading harness run waits for at
  most one in-flight live generation;
- LIVE: live-answer generation;
- INGEST: each ingestion embedding batch, released between batches so a long
  ingestion can't starve answers.

It is held around the heavy call only, never around query embedding,
retrieval or ordinary Q&A. In-process state: correct only because production
runs a single backend process (§6.7).
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from enum import IntEnum


class Priority(IntEnum):
    COMPARE = 0
    LIVE = 1
    INGEST = 2


class LimiterTimeout(Exception):
    """The wait for the slot exceeded the caller's bound."""


class PriorityLimiter:
    def __init__(self) -> None:
        self._held = False
        # (priority, arrival sequence, future); entries whose future is already
        # done (cancelled or timed out) are skipped when the slot is handed on.
        self._waiters: list[tuple[int, int, asyncio.Future[None]]] = []
        self._seq = itertools.count()

    @property
    def held(self) -> bool:
        return self._held

    @asynccontextmanager
    async def hold(self, priority: Priority, *, timeout: float) -> AsyncIterator[float]:
        """Hold the slot for the body of the `async with`.

        Yields the seconds spent waiting (logged as `limiter_wait_ms`).
        Raises LimiterTimeout if the slot isn't granted within `timeout`.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        await self._acquire(priority, timeout)
        try:
            yield loop.time() - started
        finally:
            self._release()

    async def _acquire(self, priority: Priority, timeout: float) -> None:
        # While the slot is free there are no live waiters: a release always
        # hands the slot straight to the best live waiter, if there is one.
        if not self._held:
            self._held = True
            self._waiters.clear()
            return
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waiters, (int(priority), next(self._seq), fut))
        try:
            async with asyncio.timeout(timeout):
                await fut
        except BaseException as exc:
            # Timed out or cancelled. If the slot was granted in the same
            # instant, this waiter owns it and must pass it on.
            if fut.done() and not fut.cancelled():
                self._release()
            else:
                fut.cancel()
            if isinstance(exc, TimeoutError):
                raise LimiterTimeout(f"no slot within {timeout}s") from None
            raise

    def _release(self) -> None:
        while self._waiters:
            _, _, fut = heapq.heappop(self._waiters)
            if not fut.done():
                fut.set_result(None)  # the slot passes directly; _held stays True
                return
        self._held = False


# The single process-wide instance used by compare, live answers and ingestion.
heavy_work = PriorityLimiter()
