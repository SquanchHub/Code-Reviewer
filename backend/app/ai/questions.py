"""Question generation with retrieval, and the checks every question must pass to be stored.

Targets
    Up to ``MAX_TARGETS`` symbols per feature: the entry point first, then members by depth.
    A symbol is a target of one feature only (the first, by feature id), and every feature
    keeps at least its own entry point.

Grounding (one ``QuestionBatch`` call per feature)
    Each target's own lines, plus up to ``MAX_NEIGHBOURS`` direct callers and callees from
    resolved ``call_edges``, with line caps. Never the whole repo. The batch's files are
    loaded once (``FileTexts``).

Acceptance (citation or silence)
    A question is stored, as ``verified = true``, only if its symbol is a target of that
    batch, its cite is in that symbol's file, ``verify_citation`` passes, it does not repeat a
    comment or docstring line from the code it was given or a line of the assignment spec, and
    its (symbol, type) pair is new. Anything else is
    dropped and never stored.

Small repos
    The type order runs on across features (``type_offset``). If the repo then has fewer than
    ``MIN_QUESTIONS`` questions or ``MIN_TYPES`` types, one more pass asks the same targets
    with the offset moved by one, skipping symbols that already have two questions. With the
    mock, N symbols give at most 2N questions; below that the repo keeps what it has.

Re-runs
    A feature that already has verified questions is skipped in the first pass, and pairs are
    never repeated. Nothing is deleted: answers hang off questions.
"""

from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.ai.prompts import messages_for
from app.ai.provider import ModelError, ModelProvider
from app.ai.retrieval import FileTexts, echoes_repo_text, spec_lines
from app.ai.schemas import GeneratedQuestion, QuestionBatch
from app.graph.citations import verify_citation
from app.models import (
    AssignmentSpec,
    CallEdge,
    Feature,
    FeatureSymbol,
    Question,
    QuestionType,
    Symbol,
)

log = logging.getLogger(__name__)

MAX_TARGETS = 5
MAX_SYMBOL_LINES = 60
MAX_NEIGHBOURS = 4  # per target
MAX_NEIGHBOUR_LINES = 25
MAX_PER_SYMBOL = 2  # the second pass skips symbols that already have this many
MIN_QUESTIONS = 10
MIN_TYPES = 3


@dataclass
class Batch:
    feature_id: int
    targets: list[Symbol]
    type_offset: int


def plan_batches(db: Session, repo_id: int) -> list[Batch]:
    """One batch per feature, in feature id order, with its targets and type offset.

    Depends only on the graph, so a re-run plans the same batches and offsets.
    """
    features = db.scalars(
        select(Feature).where(Feature.repo_id == repo_id).order_by(Feature.id)
    ).all()
    entry_ids = {f.entry_symbol_id for f in features}
    assigned: set[int] = set()
    batches: list[Batch] = []
    offset = 0
    for feature in features:
        entry = db.get(Symbol, feature.entry_symbol_id)
        if entry is None:
            continue
        members = db.scalars(
            select(Symbol)
            .join(FeatureSymbol, FeatureSymbol.symbol_id == Symbol.id)
            .where(FeatureSymbol.feature_id == feature.id)
            .order_by(FeatureSymbol.depth, Symbol.id)
        ).all()
        targets = [entry]
        for sym in members:
            if len(targets) >= MAX_TARGETS:
                break
            if sym.id in assigned or sym.id in entry_ids:
                continue
            targets.append(sym)
        assigned.update(s.id for s in targets)
        batches.append(Batch(feature.id, targets, offset))
        offset += len(targets)
    return batches


def generate_questions(
    db: Session, repo_id: int, provider: ModelProvider, *, max_features: int | None = None
) -> int:
    """Generate, check and store questions for the repo. Returns how many were stored.

    Never raises on a model failure: a failed batch is skipped and logged.
    """
    batches = plan_batches(db, repo_id)
    spec = db.scalar(select(AssignmentSpec.content).where(AssignmentSpec.repo_id == repo_id))
    stored = 0

    done = {
        fid
        for fid in db.scalars(
            select(Question.feature_id).where(Question.repo_id == repo_id, Question.verified)
        )
    }
    first = [b for b in batches if b.feature_id not in done]
    if max_features is not None:
        first = first[:max_features]
    for batch in first:
        stored += _run_batch(db, repo_id, provider, batch, batch.type_offset, spec)

    count, types = _repo_totals(db, repo_id)
    if count < MIN_QUESTIONS or types < MIN_TYPES:
        per_symbol = _per_symbol(db, repo_id)
        second = []
        for batch in batches:
            targets = [t for t in batch.targets if per_symbol[t.id] < MAX_PER_SYMBOL]
            if targets:
                second.append(Batch(batch.feature_id, targets, batch.type_offset + 1))
        if max_features is not None:
            second = second[:max_features]
        for batch in second:
            stored += _run_batch(db, repo_id, provider, batch, batch.type_offset, spec)
        count, types = _repo_totals(db, repo_id)
        if count < MIN_QUESTIONS or types < MIN_TYPES:
            log.info("repo %s has %d verified questions of %d types after the second pass",
                     repo_id, count, types)  # fmt: skip
    return stored


def _repo_totals(db: Session, repo_id: int) -> tuple[int, int]:
    types = db.scalars(
        select(Question.type).where(Question.repo_id == repo_id, Question.verified)
    ).all()
    return len(types), len(set(types))


def _per_symbol(db: Session, repo_id: int) -> Counter[int]:
    return Counter(
        db.scalars(select(Question.symbol_id).where(Question.repo_id == repo_id, Question.verified))
    )


def _run_batch(
    db: Session,
    repo_id: int,
    provider: ModelProvider,
    batch: Batch,
    type_offset: int,
    spec: str | None,
) -> int:
    try:
        return _ask(db, repo_id, provider, batch, type_offset, spec)
    except ModelError as exc:
        log.warning("feature %s question batch failed, skipped: %s", batch.feature_id, exc)
    except Exception:
        log.exception("feature %s question batch crashed, skipped", batch.feature_id)
    return 0


def _neighbours(db: Session, repo_id: int, targets: list[Symbol]) -> dict[int, list]:
    """Direct callees, then callers, per target over resolved edges: target id -> [(rel, sym)]."""
    ids = [t.id for t in targets]
    edges = db.scalars(
        select(CallEdge)
        .where(
            CallEdge.repo_id == repo_id,
            CallEdge.resolved,
            CallEdge.callee_id.is_not(None),
            or_(CallEdge.caller_id.in_(ids), CallEdge.callee_id.in_(ids)),
        )
        .order_by(CallEdge.call_line, CallEdge.id)
    ).all()
    other_ids = {e.callee_id for e in edges} | {e.caller_id for e in edges}
    symbols = {s.id: s for s in db.scalars(select(Symbol).where(Symbol.id.in_(other_ids)))}
    found: dict[int, list] = {}
    for target in targets:
        seen: set[int] = {target.id}
        rels = []
        for rel, key, other in (("callee", "caller_id", "callee_id"),
                                ("caller", "callee_id", "caller_id")):  # fmt: skip
            for e in edges:
                sid = getattr(e, other)
                if getattr(e, key) == target.id and sid not in seen and sid in symbols:
                    seen.add(sid)
                    rels.append((rel, symbols[sid]))
        found[target.id] = rels[:MAX_NEIGHBOURS]
    return found


def _ask(
    db: Session,
    repo_id: int,
    provider: ModelProvider,
    batch: Batch,
    type_offset: int,
    spec: str | None,
) -> int:
    neighbours = _neighbours(db, repo_id, batch.targets)
    file_ids = {t.file_id for t in batch.targets}
    file_ids |= {s.file_id for rels in neighbours.values() for _, s in rels}
    texts = FileTexts(db, repo_id, file_ids)

    symbols_data, neighbour_data = [], []
    by_qualname: dict[str, Symbol] = {}
    quoted: set[str] = spec_lines(spec)
    for target in batch.targets:
        code = texts.code(target, MAX_SYMBOL_LINES)
        if code is None:
            continue
        by_qualname[target.qualname] = target
        shown_end = min(target.end_line, target.start_line + MAX_SYMBOL_LINES - 1)
        quoted |= texts.quoted_text_in(target.file_id, target.start_line, shown_end)
        symbols_data.append({
            "qualname": target.qualname,
            "path": texts.path(target.file_id),
            "start_line": target.start_line,
            "end_line": target.end_line,
            "code": code,
        })  # fmt: skip
        for rel, sym in neighbours[target.id]:
            n_code = texts.code(sym, MAX_NEIGHBOUR_LINES)
            if n_code is None:
                continue
            shown_end = min(sym.end_line, sym.start_line + MAX_NEIGHBOUR_LINES - 1)
            quoted |= texts.quoted_text_in(sym.file_id, sym.start_line, shown_end)
            neighbour_data.append({
                "qualname": sym.qualname,
                "relation": rel,
                "of": target.qualname,
                "path": texts.path(sym.file_id),
                "start_line": sym.start_line,
                "end_line": sym.end_line,
                "code": n_code,
            })  # fmt: skip
    if not symbols_data:
        return 0
    data = {
        "symbols": symbols_data,
        "neighbours": neighbour_data,
        "type_offset": type_offset,
        "assignment_spec": spec,
    }
    result = provider.complete_json(messages_for("question_generation", data), QuestionBatch)

    existing = {
        (sid, qtype)
        for sid, qtype in db.execute(
            select(Question.symbol_id, Question.type).where(
                Question.repo_id == repo_id, Question.verified
            )
        )
    }
    rows = []
    for q in result.questions:
        sym = _accept(db, repo_id, q, by_qualname, texts, quoted)
        if sym is None:
            continue
        pair = (sym.id, QuestionType(q.type.value))
        if pair in existing:
            log.debug("dropped repeat question on %s (%s)", q.symbol, q.type)
            continue
        existing.add(pair)
        rows.append(
            Question(
                repo_id=repo_id,
                feature_id=batch.feature_id,
                symbol_id=sym.id,
                type=pair[1],
                text=q.text,
                cite_file_id=sym.file_id,
                cite_start=q.cite.start,
                cite_end=q.cite.end,
                verified=True,
            )
        )
    if rows:
        with db.begin_nested():
            db.add_all(rows)
    return len(rows)


def _accept(
    db: Session,
    repo_id: int,
    q: GeneratedQuestion,
    by_qualname: dict[str, Symbol],
    texts: FileTexts,
    quoted: set[str],
) -> Symbol | None:
    """The target the question is about, if it passes every check; None to drop it."""
    sym = by_qualname.get(q.symbol)
    if sym is None:
        log.debug("dropped question on %s: not a target of this batch", q.symbol)
        return None
    if q.cite.file != texts.path(sym.file_id):
        log.debug("dropped question on %s: cite is in %s", q.symbol, q.cite.file)
        return None
    if not verify_citation(db, repo_id, q.cite.file, q.cite.start, q.cite.end, q.symbol):
        log.debug("dropped question on %s: citation does not verify", q.symbol)
        return None
    if echoes_repo_text(q.text, quoted):
        log.info("dropped question on %s: it repeats a comment, docstring or spec line", q.symbol)
        return None
    return sym
