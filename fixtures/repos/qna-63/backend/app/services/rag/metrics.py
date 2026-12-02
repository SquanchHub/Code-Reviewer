"""
`cpu_percent` for the pipeline metrics (docs/design-rag.md §10.3).

Average CPU use of the whole machine (0-100% of all cores) between two
`psutil.cpu_times()` snapshots. A container's /proc/stat shows the whole
machine, which is the point: Ollama and Infinity do the work, not the backend.
`psutil.cpu_percent(interval=None)` is never used, because its module-wide
state is corrupted by overlapping calls.
"""

from __future__ import annotations

from typing import Any

import psutil

CpuSnapshot = Any  # psutil's platform-specific scputimes namedtuple

# On Linux, guest time is already counted inside user and nice.
_EXCLUDED = ("guest", "guest_nice")
_IDLE = ("idle", "iowait")


def cpu_snapshot() -> CpuSnapshot:
    return psutil.cpu_times()


def _totals(snapshot: CpuSnapshot) -> tuple[float, float]:
    fields = snapshot._asdict()
    total = sum(v for k, v in fields.items() if k not in _EXCLUDED)
    idle = sum(fields.get(k, 0.0) for k in _IDLE)
    return total, total - idle


def cpu_percent_between(before: CpuSnapshot, after: CpuSnapshot) -> float:
    total_before, busy_before = _totals(before)
    total_after, busy_after = _totals(after)
    elapsed = total_after - total_before
    if elapsed <= 0:
        return 0.0
    busy = max(0.0, busy_after - busy_before)
    return round(min(100.0, 100.0 * busy / elapsed), 1)
