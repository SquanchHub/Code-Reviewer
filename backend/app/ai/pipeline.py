"""Model stages of ingestion, called by the worker (Ben, B-5) after parsing.

``run_model_stages`` is a stub until A-3 (Dec 3). The worker can already call it from Dec 2.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def run_model_stages(db: Any, repo_id: int) -> None:
    """Name each feature and generate and verify its questions for ``repo_id``.

    Contract (docs/workplan.md 4.2), kept by the stub and the real version alike:

    * Never raises. On a model failure, feature names stay NULL (shown as "pending"), the
      failure is recorded (workplan flag F1), and ingestion still finishes as ``ready``.
    * Never creates or changes graph rows (``symbols``, ``call_edges``, ``features``
      membership); it writes only ``features.name``, ``features.summary``,
      ``features.model_named`` and ``questions``.

    Stub behaviour: does nothing.
    """
    try:
        log.debug("run_model_stages stub called for repo %s; nothing to do yet", repo_id)
    except Exception:  # pragma: no cover - the stub must never raise
        pass
