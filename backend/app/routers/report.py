"""Readiness report (V-5): ``GET /repos/{id}/report?budget=`` (spec "API endpoints", §4.4).

Owner only (``get_owned_repo``: 404 for anyone else, admins and instructors included).

* ``features``: every feature of the repo, with its F2 band (``app.mastery.feature_bands``),
  the count of its nodes per band (unasked nodes count as ``not_yet``) and each node's band.
  Bands are computed from ``answers`` on each request by the same rule ``recompute_mastery``
  stores, so the report is never behind the ``mastery`` cache.
* ``review_path``: F13, cut at ``budget`` minutes (``app.review_path``).
* No percentage or overall score anywhere (spec "No single readiness %").
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.deps import current_user, get_owned_repo
from app.db import get_db
from app.mastery import feature_bands, node_bands
from app.models import Band, Feature, FeatureSymbol, Repo, User
from app.review_path import review_path

DEFAULT_BUDGET_MIN = 20
MIN_BUDGET_MIN = 1
MAX_BUDGET_MIN = 480

router = APIRouter(tags=["report"])


def feature_report(db: Session, user_id: int, repo_id: int) -> list[dict[str, Any]]:
    bands = node_bands(db, user_id, repo_id)
    fbands = feature_bands(db, user_id, repo_id)
    features = db.scalars(
        select(Feature).where(Feature.repo_id == repo_id).order_by(Feature.id)
    ).all()
    members: dict[int, list[int]] = {f.id: [] for f in features}
    for feature_id, symbol_id in db.execute(
        select(FeatureSymbol.feature_id, FeatureSymbol.symbol_id)
        .join(Feature, Feature.id == FeatureSymbol.feature_id)
        .where(Feature.repo_id == repo_id)
        .order_by(FeatureSymbol.feature_id, FeatureSymbol.depth, FeatureSymbol.symbol_id)
    ):
        members[feature_id].append(symbol_id)

    out = []
    for feature in features:
        nodes = [
            {"symbol_id": sid, "band": bands.get(sid, Band.not_yet)} for sid in members[feature.id]
        ]
        counts = {band.value: 0 for band in Band}
        for node in nodes:
            counts[node["band"].value] += 1
        out.append(
            {
                "id": feature.id,
                "name": feature.name,
                "band": fbands[feature.id].value,
                "band_counts": counts,
                "nodes": [{"symbol_id": n["symbol_id"], "band": n["band"].value} for n in nodes],
            }
        )
    return out


@router.get("/repos/{repo_id}/report")
def get_report(
    budget: int = Query(DEFAULT_BUDGET_MIN, ge=MIN_BUDGET_MIN, le=MAX_BUDGET_MIN),
    repo: Repo = Depends(get_owned_repo),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return {
        "features": feature_report(db, user.id, repo.id),
        "review_path": [
            {
                "symbol_id": item.symbol_id,
                "qualname": item.qualname,
                "path": item.path,
                "start_line": item.start_line,
                "band": item.band.value,
                "est_min": item.est_min,
                "missed": item.missed,
            }
            for item in review_path(db, user.id, repo.id, budget)
        ],
        "budget_min": budget,
    }
