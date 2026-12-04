"""Feature naming: one ``FeatureNaming`` call per feature that has no name yet.

The model sees the entry point and the code of the feature's first few members by depth. It
returns a name, a one-sentence summary and a cite of the entry point. Only ``name``,
``summary`` and ``model_named`` are written; graph membership is never touched. On any model
failure the name stays NULL, which the UI shows as "pending", and the next run tries again.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.prompts import messages_for
from app.ai.provider import ModelError, ModelProvider
from app.ai.retrieval import FileTexts, entry_label
from app.ai.schemas import FeatureNaming
from app.models import Feature, FeatureSymbol, Symbol

log = logging.getLogger(__name__)

MAX_SUBGRAPH_NODES = 8  # entry point included
MAX_NODE_LINES = 25


def name_features(
    db: Session, repo_id: int, provider: ModelProvider, *, max_features: int | None = None
) -> int:
    """Name each unnamed feature of the repo. Returns how many were named. Never raises on a
    model failure; other errors in one feature are logged and the next feature goes on."""
    features = db.scalars(
        select(Feature)
        .where(Feature.repo_id == repo_id, Feature.name.is_(None))
        .order_by(Feature.id)
    ).all()
    if max_features is not None:
        features = features[:max_features]
    named = 0
    for feature in features:
        try:
            named += _name_one(db, repo_id, feature, provider)
        except ModelError as exc:
            log.warning("feature %s naming failed, left pending: %s", feature.id, exc)
        except Exception:
            log.exception("feature %s naming crashed, left pending", feature.id)
    return named


def _name_one(db: Session, repo_id: int, feature: Feature, provider: ModelProvider) -> int:
    entry = db.get(Symbol, feature.entry_symbol_id)
    if entry is None:
        return 0
    members = db.scalars(
        select(Symbol)
        .join(FeatureSymbol, FeatureSymbol.symbol_id == Symbol.id)
        .where(FeatureSymbol.feature_id == feature.id, Symbol.id != entry.id)
        .order_by(FeatureSymbol.depth, Symbol.id)
        .limit(MAX_SUBGRAPH_NODES - 1)
    ).all()
    nodes = [entry, *members]
    texts = FileTexts(db, repo_id, (s.file_id for s in nodes))
    entry_path = texts.path(entry.file_id)
    if entry_path is None:
        return 0
    subgraph = [
        {
            "qualname": s.qualname,
            "path": texts.path(s.file_id),
            "start_line": s.start_line,
            "end_line": s.end_line,
            "code": code,
        }
        for s in nodes
        if (code := texts.code(s, MAX_NODE_LINES)) is not None
    ]
    data = {
        "entry": {
            "qualname": entry.qualname,
            "entry_kind": entry.entry_kind.value if entry.entry_kind else None,
            "label": entry_label(entry, texts),
            "path": entry_path,
            "line": entry.start_line,
        },
        "subgraph": subgraph,
    }
    result = provider.complete_json(messages_for("feature_naming", data), FeatureNaming)
    cite = result.cite
    if cite.file != entry_path or cite.end < entry.start_line or cite.start > entry.end_line:
        log.warning("feature %s naming cited %s:%s-%s, not its entry point; left pending",
                    feature.id, cite.file, cite.start, cite.end)  # fmt: skip
        return 0
    with db.begin_nested():
        feature.name = result.name
        feature.summary = result.summary
        feature.model_named = True
    return 1
