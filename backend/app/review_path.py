"""Review Path: "practice these next" within a time budget (V-5, workplan §3 F13).

F13, the rule:

* The candidates are the repo's feature nodes (``feature_symbols``; a symbol in two features is
  listed once). Each node's band is its F2 colour (``app.mastery.node_bands``; ``not_yet`` when
  it was never asked). ``strong`` nodes are left out.
* Time estimates: ``weak`` 8 min, ``not_yet`` 6 min, ``partial`` 4 min.
* Order: weakest first (``weak``, then ``not_yet``, then ``partial``), ties broken by call order
  (the node's smallest BFS depth over its features), then by file path and line so the order is
  stable.
* Cut at the budget: items are taken in order while the running total fits, and the list stops
  at the first item that doesn't fit. Nothing later jumps ahead of it, so the order shown is
  always the weakest-first order.

``missed`` lists the questions a ``weak`` or ``partial`` node was last answered weakly on: for
each question on that node, the user's latest scored answer; if that answer is ``weak`` or
``partial``, the question text is listed (latest first, at most ``MAX_MISSED``). Question text is
verified, cited text (only ``verified`` questions are ever asked), never the model's explanation.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.mastery import node_bands
from app.models import (
    Answer,
    Band,
    Feature,
    FeatureSymbol,
    Question,
    RepoFile,
    ReviewSession,
    Symbol,
)

EST_MIN: dict[Band, int] = {Band.weak: 8, Band.not_yet: 6, Band.partial: 4}
# Position in the path: lower comes first. strong is not listed.
ORDER: dict[Band, int] = {Band.weak: 0, Band.not_yet: 1, Band.partial: 2}
MAX_MISSED = 3


@dataclass(frozen=True)
class PathItem:
    symbol_id: int
    qualname: str
    path: str
    start_line: int
    band: Band
    est_min: int
    missed: list[str]


def missed_questions(db: Session, user_id: int, repo_id: int) -> dict[int, list[str]]:
    """Symbol id -> texts of questions whose latest scored answer is weak or partial."""
    rows = db.execute(
        select(Answer.id, Answer.band, Question.id, Question.symbol_id, Question.text)
        .join(Question, Question.id == Answer.question_id)
        .join(ReviewSession, ReviewSession.id == Answer.session_id)
        .where(
            ReviewSession.user_id == user_id,
            Question.repo_id == repo_id,
            Answer.band.is_not(None),
        )
        .order_by(Answer.id.desc())
    ).all()
    seen: set[int] = set()
    missed: dict[int, list[str]] = {}
    for _aid, band, question_id, symbol_id, text in rows:  # latest first
        if question_id in seen:
            continue
        seen.add(question_id)
        if band not in (Band.weak, Band.partial):
            continue
        texts = missed.setdefault(symbol_id, [])
        if text not in texts and len(texts) < MAX_MISSED:
            texts.append(text)
    return missed


def candidates(db: Session, user_id: int, repo_id: int) -> list[PathItem]:
    """Every non-strong feature node of the repo, in Review Path order (not cut)."""
    rows = db.execute(
        select(
            Symbol.id,
            Symbol.qualname,
            RepoFile.path,
            Symbol.start_line,
            func.min(FeatureSymbol.depth),
        )
        .join(FeatureSymbol, FeatureSymbol.symbol_id == Symbol.id)
        .join(Feature, Feature.id == FeatureSymbol.feature_id)
        .join(RepoFile, RepoFile.id == Symbol.file_id)
        .where(Feature.repo_id == repo_id)
        .group_by(Symbol.id, Symbol.qualname, RepoFile.path, Symbol.start_line)
    ).all()
    bands = node_bands(db, user_id, repo_id)
    missed = missed_questions(db, user_id, repo_id)

    keyed: list[tuple[tuple, PathItem]] = []
    for symbol_id, qualname, path, start_line, depth in rows:
        band = bands.get(symbol_id, Band.not_yet)
        if band == Band.strong:
            continue
        item = PathItem(
            symbol_id=symbol_id,
            qualname=qualname,
            path=path,
            start_line=start_line,
            band=band,
            est_min=EST_MIN[band],
            missed=missed.get(symbol_id, []) if band != Band.not_yet else [],
        )
        keyed.append(((ORDER[band], depth, path, start_line, symbol_id), item))
    keyed.sort(key=lambda pair: pair[0])
    return [item for _, item in keyed]


def review_path(db: Session, user_id: int, repo_id: int, budget_min: int) -> list[PathItem]:
    """The Review Path cut at ``budget_min`` minutes (F13)."""
    path: list[PathItem] = []
    total = 0
    for item in candidates(db, user_id, repo_id):
        if total + item.est_min > budget_min:
            break
        path.append(item)
        total += item.est_min
    return path
