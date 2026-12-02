"""
Unit tests for the heavy-work priority limiter (docs/design-rag.md §6.8, §16).

One slot; waiters are served by priority class (compare, then live, then
ingestion), first-in first-out within a class; a wait that exceeds its bound
raises LimiterTimeout; a waiter that gives up never leaks the slot.

Run with:
    cd tests/unit && pytest test_rag_limiter.py -v
"""

from __future__ import annotations

import asyncio

import pytest

from app.services.rag.limiter import LimiterTimeout, Priority, PriorityLimiter


async def _settle() -> None:
    """Let every runnable task reach its next await."""
    for _ in range(5):
        await asyncio.sleep(0)


async def _hold_until(limiter, priority, order, label, release: asyncio.Event):
    async with limiter.hold(priority, timeout=5):
        order.append(label)
        await release.wait()


async def test_compare_is_served_before_waiting_live_and_ingestion():
    limiter = PriorityLimiter()
    order: list[str] = []
    gate = asyncio.Event()
    go = asyncio.Event()
    go.set()

    holder = asyncio.create_task(
        _hold_until(limiter, Priority.LIVE, order, "holder", gate)
    )
    await _settle()
    # Enqueue lowest priority first, so arrival order is the opposite of
    # the order they must be served in.
    waiters = [
        asyncio.create_task(_hold_until(limiter, Priority.INGEST, order, "ingest", go)),
        asyncio.create_task(_hold_until(limiter, Priority.LIVE, order, "live", go)),
        asyncio.create_task(
            _hold_until(limiter, Priority.COMPARE, order, "compare", go)
        ),
    ]
    await _settle()
    assert order == ["holder"]

    gate.set()
    await asyncio.gather(holder, *waiters)
    assert order == ["holder", "compare", "live", "ingest"]


async def test_fifo_within_a_class():
    limiter = PriorityLimiter()
    order: list[str] = []
    gate = asyncio.Event()
    go = asyncio.Event()
    go.set()

    holder = asyncio.create_task(
        _hold_until(limiter, Priority.COMPARE, order, "holder", gate)
    )
    await _settle()
    waiters = []
    for i in range(4):
        waiters.append(
            asyncio.create_task(
                _hold_until(limiter, Priority.INGEST, order, f"i{i}", go)
            )
        )
        await _settle()

    gate.set()
    await asyncio.gather(holder, *waiters)
    assert order == ["holder", "i0", "i1", "i2", "i3"]


async def test_timeout_raises_and_does_not_leak_the_slot():
    limiter = PriorityLimiter()
    gate = asyncio.Event()
    holder = asyncio.create_task(_hold_until(limiter, Priority.LIVE, [], "h", gate))
    await _settle()

    with pytest.raises(LimiterTimeout):
        async with limiter.hold(Priority.COMPARE, timeout=0.05):
            pass

    gate.set()
    await holder
    async with limiter.hold(Priority.INGEST, timeout=0.5):
        pass
    assert not limiter.held


async def test_cancelled_waiter_does_not_leak_the_slot():
    limiter = PriorityLimiter()
    gate = asyncio.Event()
    go = asyncio.Event()
    go.set()
    order: list[str] = []
    holder = asyncio.create_task(_hold_until(limiter, Priority.LIVE, order, "h", gate))
    await _settle()
    doomed = asyncio.create_task(_hold_until(limiter, Priority.COMPARE, order, "x", go))
    after = asyncio.create_task(
        _hold_until(limiter, Priority.INGEST, order, "after", go)
    )
    await _settle()

    doomed.cancel()
    await _settle()
    gate.set()
    await asyncio.gather(holder, after)
    with pytest.raises(asyncio.CancelledError):
        await doomed
    assert order == ["h", "after"]
    assert not limiter.held


async def test_waiter_cancelled_after_being_granted_passes_the_slot_on():
    """The release hands the slot to a waiter, which is cancelled before it
    runs: it must pass the slot on rather than keep it forever."""
    limiter = PriorityLimiter()
    gate = asyncio.Event()
    go = asyncio.Event()
    go.set()
    order: list[str] = []
    holder = asyncio.create_task(_hold_until(limiter, Priority.LIVE, order, "h", gate))
    await _settle()
    granted = asyncio.create_task(
        _hold_until(limiter, Priority.COMPARE, order, "granted", go)
    )
    nxt = asyncio.create_task(_hold_until(limiter, Priority.INGEST, order, "next", go))
    await _settle()

    gate.set()
    # One step: the holder exits and grants the slot to `granted`, which has
    # not run yet when it is cancelled.
    while not holder.done():
        await asyncio.sleep(0)
    granted.cancel()
    await nxt
    with pytest.raises(asyncio.CancelledError):
        await granted
    assert order == ["h", "next"]
    assert not limiter.held


async def test_hold_reports_the_wait():
    limiter = PriorityLimiter()
    async with limiter.hold(Priority.LIVE, timeout=1) as waited:
        assert waited == pytest.approx(0, abs=0.05)

    gate = asyncio.Event()
    holder = asyncio.create_task(_hold_until(limiter, Priority.LIVE, [], "h", gate))
    await _settle()
    asyncio.get_running_loop().call_later(0.1, gate.set)
    async with limiter.hold(Priority.COMPARE, timeout=1) as waited:
        assert waited >= 0.09
    await holder
