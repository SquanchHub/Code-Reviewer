"""Model stages of ingestion, called by the worker (Ben, B-5) after parsing.

``run_model_stages`` names the repo's features (``app.ai.naming``), then generates and checks
their questions (``app.ai.questions``).

Transactions: it never commits. Each write goes in a savepoint, so a failed write undoes only
itself, and the worker commits at the end. The worker should commit the graph *before* calling
this, so slow model calls don't hold the graph's transaction open.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.ai.naming import name_features
from app.ai.provider import ModelProvider, get_provider
from app.ai.questions import generate_questions

log = logging.getLogger(__name__)


def run_model_stages(
    db: Session,
    repo_id: int,
    *,
    provider: ModelProvider | None = None,
    max_features: int | None = None,
) -> None:
    """Name each feature and generate and verify its questions for ``repo_id``.

    Contract (docs/workplan.md 4.2):

    * Never raises. On a model failure, feature names stay NULL (shown as "pending") and
      ingestion still finishes as ``ready``. Failures are logged; the F1 audit rows
      (``model_error`` / ``model_timeout``) come with ``write_audit`` in A-6.
    * Never creates or changes graph rows (``symbols``, ``call_edges``, ``features``
      membership); it writes only ``features.name``, ``features.summary``,
      ``features.model_named`` and ``questions``. Only verified questions are stored.
    * Idempotent: a re-run skips named features and features that already have questions,
      never repeats a (symbol, type) pair and deletes nothing.

    ``provider`` defaults to ``get_provider()`` (``MODEL_PROVIDER``). ``max_features`` caps
    how many features each stage sends to the model in this run (None = all); the rest stay
    pending for a later run. It is meant for Gemini runs, where every feature costs two calls.
    """
    try:
        provider = provider or get_provider()
        named = name_features(db, repo_id, provider, max_features=max_features)
        stored = generate_questions(db, repo_id, provider, max_features=max_features)
        log.info("repo %s: named %d features, stored %d verified questions",
                 repo_id, named, stored)  # fmt: skip
    except Exception:
        log.exception("model stages failed for repo %s; graph kept, names left pending", repo_id)
