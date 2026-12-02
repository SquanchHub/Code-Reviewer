"""
Per-process backlog of live AI answers (docs/design-rag.md §6.4).

At most AI_BACKLOG_MAX attempts may be pending or running in this process.
`try_reserve()` takes a slot without awaiting, so the check and the increment
can't interleave with another request. A Reservation has one owner at a time
(the request handler, then `run_attempt`), and `release()` is idempotent: the
first call frees the slot, later calls do nothing. So no path can release
twice or free someone else's slot.

`bind()` ties a handed-off reservation to its question, so the sweeper can
release it if the background task never starts (`release_for`, §6.7). The
backlog is in memory: it dies with the process, and startup recovery fails
the attempts it was tracking.
"""

from __future__ import annotations

from ...config import settings


class Reservation:
    def __init__(self, backlog: AiBacklog) -> None:
        self._backlog = backlog
        self._released = False
        self.question_id: int | None = None

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._backlog._free(self)


class AiBacklog:
    def __init__(self, limit: int | None = None) -> None:
        self._limit = limit
        self._held = 0
        self._bound: dict[int, Reservation] = {}

    @property
    def limit(self) -> int:
        return settings.AI_BACKLOG_MAX if self._limit is None else self._limit

    @property
    def held(self) -> int:
        return self._held

    def try_reserve(self) -> Reservation | None:
        if self._held >= self.limit:
            return None
        self._held += 1
        return Reservation(self)

    def bind(self, reservation: Reservation, question_id: int) -> None:
        reservation.question_id = question_id
        self._bound[question_id] = reservation

    def release_for(self, question_id: int) -> bool:
        """Release the reservation bound to a question, if it's still held."""
        reservation = self._bound.get(question_id)
        if reservation is None or reservation.released:
            return False
        reservation.release()
        return True

    def _free(self, reservation: Reservation) -> None:
        self._held -= 1
        qid = reservation.question_id
        if qid is not None and self._bound.get(qid) is reservation:
            del self._bound[qid]


# The single process-wide backlog.
ai_backlog = AiBacklog()
