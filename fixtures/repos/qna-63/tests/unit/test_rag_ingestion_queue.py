"""
Unit tests for the in-process ingestion queue (docs/design-rag.md §6.8:
≤ 1 running + INGEST_QUEUE_MAX queued per process, beyond that 409).

Run with:
    cd tests/unit && pytest test_rag_ingestion_queue.py -v
"""

from __future__ import annotations

import asyncio

import pytest

from app.services.rag.ingestion import IngestionQueue, IngestRefused


def _queue(log: list, gate: asyncio.Event | None = None, max_queued: int = 2):
    async def execute(run_id: int) -> None:
        log.append(("start", run_id))
        if gate is not None:
            await gate.wait()
        log.append(("end", run_id))

    return IngestionQueue(execute, max_queued=lambda: max_queued)


def test_runs_execute_one_at_a_time_in_order():
    async def main():
        log: list = []
        gate = asyncio.Event()
        q = _queue(log, gate)
        for run_id, profile_id in ((1, 10), (2, 20), (3, 30)):
            q.enqueue(q.reserve(profile_id), run_id)
        await asyncio.sleep(0.05)
        assert log == [("start", 1)]
        gate.set()
        await q.drain()
        return log

    assert asyncio.run(main()) == [
        ("start", 1),
        ("end", 1),
        ("start", 2),
        ("end", 2),
        ("start", 3),
        ("end", 3),
    ]


def test_capacity_is_one_running_plus_max_queued():
    async def main():
        gate = asyncio.Event()
        q = _queue([], gate, max_queued=2)
        q.enqueue(q.reserve(1), 1)
        await asyncio.sleep(0.01)  # run 1 is now running
        q.enqueue(q.reserve(2), 2)
        q.enqueue(q.reserve(3), 3)
        with pytest.raises(IngestRefused) as exc:
            q.reserve(4)
        assert exc.value.code == "queue_full"
        gate.set()
        await q.drain()
        q.enqueue(q.reserve(4), 4)  # room again
        await q.drain()

    asyncio.run(main())


def test_reservations_count_before_the_run_row_exists():
    async def main():
        q = _queue([], asyncio.Event(), max_queued=0)
        q.reserve(1)  # not yet enqueued: the request is still committing
        with pytest.raises(IngestRefused) as exc:
            q.reserve(2)
        assert exc.value.code == "queue_full"

    asyncio.run(main())


def test_a_profile_can_have_only_one_run_in_flight():
    async def main():
        gate = asyncio.Event()
        q = _queue([], gate)
        token = q.reserve(7)
        with pytest.raises(IngestRefused) as exc:
            q.reserve(7)  # reserved, not yet enqueued
        assert exc.value.code == "run_active"
        q.enqueue(token, 1)
        await asyncio.sleep(0.01)
        with pytest.raises(IngestRefused):
            q.reserve(7)  # running
        gate.set()
        await q.drain()
        q.enqueue(q.reserve(7), 2)  # finished: allowed again
        await q.drain()

    asyncio.run(main())


def test_a_cancelled_reservation_frees_its_slot():
    async def main():
        q = _queue([], max_queued=0)
        token = q.reserve(1)
        q.cancel(token)
        q.cancel(token)  # idempotent
        q.enqueue(q.reserve(1), 1)
        await q.drain()

    asyncio.run(main())


def test_a_failing_run_does_not_stop_the_worker():
    async def main():
        log = []

        async def execute(run_id):
            log.append(run_id)
            if run_id == 1:
                raise RuntimeError("boom")

        q = IngestionQueue(execute, max_queued=lambda: 2)
        q.enqueue(q.reserve(1), 1)
        q.enqueue(q.reserve(2), 2)
        await q.drain()
        return log

    assert asyncio.run(main()) == [1, 2]
