"""Mastery: per-feature bands derived from a student's scored answers (V-4, workplan §3 F2, §4.2).

F2, the rule every view shares:

* A **node's colour** is the band of the user's latest scored answer (highest ``answers.id``,
  ``band`` not NULL) on a question whose ``symbol_id`` is that node; ``not_yet`` if there is none.
  This is the same rule the Feature Graph uses for node colours, so the two never disagree.
  Answers in every one of the user's sessions on the repo count, active or ended.
* A **feature's band** is the lowest colour among its *asked* nodes (nodes with a scored answer),
  in the order strong > partial > weak > not_yet; ``not_yet`` if no node was asked. A feature's
  nodes are its ``feature_symbols``, so a symbol shared by two features colours both.

``mastery`` holds one row per (user, feature) and is a cache of that rule. It is recomputed after
every scored answer in ``POST /sessions/{sid}/answers`` (so an abandoned, never-ended session
still counts), by ``POST /sessions/{sid}/end`` (Arjun) and by an instructor's band change on a
flag (V-6, which rewrites ``answers.band`` first). ``recompute_mastery`` flushes and leaves the
commit to the caller.

Routes call ``refresh_mastery`` *after* committing the change it reflects, never inside that
transaction: two requests of one student (two tabs, a double submit) would otherwise both see no
row and both insert one, and the duplicate key would roll back the second request's score with
it. ``refresh_mastery`` runs in its own transaction, locks the student's ``users`` row first so
recomputes of one student take turns, and only then reads answers, so on MySQL (REPEATABLE READ,
whose snapshot starts at the first plain read) it sees every answer committed before it got the
lock. If it still fails, the change it follows is already saved; the cache catches up on the next
recompute.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import Answer, Band, Feature, FeatureSymbol, Mastery, Question, ReviewSession, User

log = logging.getLogger(__name__)

# Lower rank = weaker. A feature takes the lowest rank among its asked nodes.
RANK: dict[Band, int] = {Band.not_yet: 0, Band.weak: 1, Band.partial: 2, Band.strong: 3}


def node_bands(db: Session, user_id: int, repo_id: int) -> dict[int, Band]:
    """F2 node colours: symbol id -> band of the latest scored answer. Unasked nodes are absent."""
    rows = db.execute(
        select(Question.symbol_id, Answer.band)
        .join(Question, Question.id == Answer.question_id)
        .join(ReviewSession, ReviewSession.id == Answer.session_id)
        .where(
            ReviewSession.user_id == user_id,
            Question.repo_id == repo_id,
            Answer.band.is_not(None),
        )
        .order_by(Answer.id)
    ).all()
    bands: dict[int, Band] = {}
    for symbol_id, band in rows:  # ascending, so the latest answer wins
        bands[symbol_id] = band
    return bands


def feature_bands(db: Session, user_id: int, repo_id: int) -> dict[int, Band]:
    """F2 feature bands for every feature of the repo (``not_yet`` when nothing was asked)."""
    nodes = node_bands(db, user_id, repo_id)
    result = {fid: Band.not_yet for fid in db.scalars(
        select(Feature.id).where(Feature.repo_id == repo_id)
    )}  # fmt: skip
    asked: dict[int, Band] = {}
    for feature_id, symbol_id in db.execute(
        select(FeatureSymbol.feature_id, FeatureSymbol.symbol_id)
        .join(Feature, Feature.id == FeatureSymbol.feature_id)
        .where(Feature.repo_id == repo_id)
    ):
        band = nodes.get(symbol_id)
        if band is None:
            continue
        lowest = asked.get(feature_id)
        if lowest is None or RANK[band] < RANK[lowest]:
            asked[feature_id] = band
    result.update(asked)
    return result


def recompute_mastery(db: Session, user_id: int, repo_id: int) -> None:
    """Rewrite the user's ``mastery`` rows for every feature of the repo. Flushes, no commit.

    Pending changes are flushed first (sessions don't autoflush), so a band the caller just set
    on an answer is counted."""
    db.flush()
    bands = feature_bands(db, user_id, repo_id)
    if not bands:
        return
    existing = {
        row.feature_id: row
        for row in db.scalars(
            select(Mastery).where(Mastery.user_id == user_id, Mastery.feature_id.in_(bands))
        )
    }
    for feature_id, band in bands.items():
        row = existing.get(feature_id)
        if row is None:
            db.add(Mastery(user_id=user_id, feature_id=feature_id, band=band))
        elif row.band != band:
            row.band = band  # updated_at moves only when the band does (onupdate)
    db.flush()


def refresh_mastery(db: Session, user_id: int, repo_id: int) -> None:
    """Recompute and commit the user's mastery in a transaction of its own (see the module
    docstring). Call it after committing the change it reflects. Never raises: a failure is
    logged and rolled back, and the next recompute repairs the cache."""
    if db.in_transaction() and (db.new or db.dirty or db.deleted):
        raise RuntimeError("commit the change before refresh_mastery")
    db.commit()  # end the caller's transaction, and with it MySQL's read snapshot
    try:
        db.execute(select(User.id).where(User.id == user_id).with_for_update())
        recompute_mastery(db, user_id, repo_id)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        log.exception("mastery recompute failed for user %s, repo %s", user_id, repo_id)


def band_counts(db: Session, user_id: int, repo_id: int) -> dict[str, int]:
    """Features of the repo per mastery band, every band present. A feature with no row yet
    (never recomputed) counts as ``not_yet``."""
    counts = {band.value: 0 for band in Band}
    rows = db.execute(
        select(Mastery.band)
        .select_from(Feature)
        .outerjoin(Mastery, (Mastery.feature_id == Feature.id) & (Mastery.user_id == user_id))
        .where(Feature.repo_id == repo_id)
    ).all()
    for (band,) in rows:
        counts[(band or Band.not_yet).value] += 1
    return counts
