"""Build a repo's Feature Graph and store it (B-5). Called by the worker's parsing stage.

`extract_graph(files)` is pure: `{path: text}` in, symbols, entry points, edges, features and
parse errors out. `build_graph(db, repo_id)` runs it on the repo's stored (scrubbed)
`repo_files` and replaces that repo's `symbols`, `call_edges`, `features` and
`feature_symbols` rows. It flushes but does not commit; the worker owns the transaction and
then calls `app.ai.pipeline.run_model_stages`.

Questions cascade from features and symbols, and answers and mastery from those, so a rebuild
would silently delete a student's review history. `build_graph` therefore refuses
(`GraphLockedError`, code `graph_locked`) once the repo has any review session, before it
deletes anything (review of !8).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import Session

from app import models as m
from app.graph.edges import Edge, extract_edges
from app.graph.entry_points import EntryPoint, find_entry_points
from app.graph.features import Feature, build_features
from app.graph.parse import ParsedRepo, parse_repo

ENTRY_KIND = {"route": m.EntryKind.route, "main": m.EntryKind.main, "cli": m.EntryKind.cli}
SYMBOL_KIND = {"function": m.SymbolKind.function, "method": m.SymbolKind.method,
               "class": m.SymbolKind.klass}  # fmt: skip


class GraphLockedError(RuntimeError):
    """The repo already has review sessions; its graph (and so its questions) must not change."""

    code = "graph_locked"


@dataclass
class Graph:
    parsed: ParsedRepo
    entries: list[EntryPoint]
    edges: list[Edge]
    features: list[Feature]

    @property
    def parse_errors(self) -> list[dict]:
        return self.parsed.parse_errors


def extract_graph(files: dict[str, str]) -> Graph:
    parsed = parse_repo(files)
    entries = find_entry_points(parsed)
    edges = extract_edges(parsed)
    return Graph(parsed, entries, edges, build_features(entries, edges))


def build_graph(db: Session, repo_id: int) -> Graph:
    if db.scalar(select(exists().where(m.ReviewSession.repo_id == repo_id))):
        raise GraphLockedError(
            f"Repo {repo_id} has review sessions; rebuilding its graph would delete answers."
        )
    rows = db.execute(
        select(m.RepoFile.id, m.RepoFile.path, m.RepoFile.content).where(
            m.RepoFile.repo_id == repo_id, m.RepoFile.path.like("%.py")
        )
    ).all()
    file_ids = {path: fid for fid, path, _ in rows}
    graph = extract_graph({path: content for _, path, content in rows})

    for model in (m.Feature, m.CallEdge, m.Symbol):  # children cascade from these
        db.execute(delete(model).where(model.repo_id == repo_id))

    entries = {e.qualname: e for e in graph.entries}
    rows: dict[str, m.Symbol] = {}
    for sym in graph.parsed.symbols.values():
        entry = entries.get(sym.qualname)
        rows[sym.qualname] = m.Symbol(
            repo_id=repo_id,
            file_id=file_ids[sym.path],
            qualname=sym.qualname,
            kind=SYMBOL_KIND[sym.kind],
            start_line=sym.start_line,
            end_line=sym.end_line,
            is_entry_point=entry is not None,
            entry_kind=ENTRY_KIND[entry.kind] if entry else None,
            is_pure=False,  # F12
        )
    db.add_all(rows.values())
    db.flush()  # one batched INSERT; assigns ids
    ids = {q: row.id for q, row in rows.items()}

    db.add_all(
        m.CallEdge(
            repo_id=repo_id,
            caller_id=ids[e.caller],
            callee_id=ids[e.callee] if e.callee else None,
            callee_text=e.callee_text,
            resolved=e.callee is not None,
            call_line=e.line,
        )
        for e in graph.edges
    )
    feature_rows = [
        m.Feature(repo_id=repo_id, entry_symbol_id=ids[f.entry.qualname]) for f in graph.features
    ]
    db.add_all(feature_rows)
    db.flush()
    db.add_all(
        m.FeatureSymbol(feature_id=row.id, symbol_id=ids[q], depth=d)
        for row, feat in zip(feature_rows, graph.features, strict=True)
        for q, d in feat.depths.items()
    )
    db.flush()
    return graph
