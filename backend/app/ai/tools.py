"""The interviewer's tools, bound to one turn of one review session.

A ``ToolBox`` is built per turn from a session the router has already loaded through
``get_owned_session``, so every tool is scoped to the caller's own repo:

* ``get_lines``, ``get_feature_subgraph`` and ``verify_citation`` are read-only and read only
  that repo (a feature or file of another repo is "not found").
* ``record_score`` is the only writing tool. In a scoring turn the box holds the one ``Answer``
  row being scored and writes only to that object; it never looks an answer up by id. Any other
  ``answer_id``, a second call, a call in an asking turn, or a failed check is refused and ends
  the attempt (``AttemptFailed``).

Every result is JSON wrapped with ``wrap_untrusted("repo_data", ...)``: tool results carry repo
text, which is data, never instructions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.provider import ToolCall, ToolSpec, wrap_untrusted
from app.ai.schemas import (
    TOOL_ARGS,
    GetFeatureSubgraphArgs,
    GetLinesArgs,
    RecordScoreArgs,
    VerifyCitationArgs,
)
from app.ai.scoring import (
    ResolvedCite,
    ScoreCheckFailed,
    check_quote,
    resolve_cite,
    verbatim_quote,
)
from app.graph.citations import CitationError, get_lines, verify_citation
from app.models import Answer, Band, CallEdge, Feature, FeatureSymbol, RepoFile, Symbol

MAX_LINES_PER_CALL = 80  # get_lines reads a window, never a whole large file

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec(
        name="get_feature_subgraph",
        description="The functions of one feature (qualname, path, line range) and its calls.",
        args_schema=GetFeatureSubgraphArgs,
    ),
    ToolSpec(
        name="get_lines",
        description=f"Lines start..end of a repo file (at most {MAX_LINES_PER_CALL} lines).",
        args_schema=GetLinesArgs,
    ),
    ToolSpec(
        name="verify_citation",
        description="Whether lines start..end of a file exist and contain the symbol's name.",
        args_schema=VerifyCitationArgs,
    ),
    ToolSpec(
        name="record_score",
        description="Record the band, a verbatim evidence quote and a code cite for the answer "
        "being reviewed. Only that answer_id is accepted.",
        args_schema=RecordScoreArgs,
    ),
]


class AttemptFailed(Exception):
    """The current scoring attempt can't produce a stored score. ``code`` is snake_case."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def utcnow() -> datetime:
    """Naive UTC, the convention of every DateTime column here."""
    return datetime.now(UTC).replace(tzinfo=None)


@dataclass
class ToolBox:
    db: Session
    repo_id: int
    answer: Answer | None = None  # set only in a scoring turn
    answer_text: str = ""
    recorded: ResolvedCite | None = None
    calls: list[str] = field(default_factory=list)  # tool names, in order (for logs and tests)

    @property
    def specs(self) -> list[ToolSpec]:
        return TOOL_SPECS

    def run(self, call: ToolCall) -> str:
        """Run one tool call and return its wrapped result. Raises AttemptFailed only for a
        refused or failed record_score; other problems come back as an error result."""
        self.calls.append(call.name)
        schema = TOOL_ARGS.get(call.name)
        if schema is None:
            return _result({"error": "unknown_tool", "detail": f"No tool {call.name!r}."})
        try:
            args = schema.model_validate(call.arguments)
        except ValidationError as exc:
            if call.name == "record_score":
                raise AttemptFailed("invalid_arguments", str(exc)) from exc
            return _result({"error": "invalid_arguments", "detail": _first_error(exc)})
        if isinstance(args, GetLinesArgs):
            return self._get_lines(args)
        if isinstance(args, GetFeatureSubgraphArgs):
            return self._subgraph(args)
        if isinstance(args, VerifyCitationArgs):
            ok = verify_citation(
                self.db, self.repo_id, args.file, args.start, args.end, args.symbol
            )
            return _result({"verified": ok})
        assert isinstance(args, RecordScoreArgs)
        return self._record_score(args)

    # read-only tools ---------------------------------------------------------------------

    def _get_lines(self, args: GetLinesArgs) -> str:
        end = min(args.end, args.start + MAX_LINES_PER_CALL - 1)
        try:
            lines = get_lines(self.db, self.repo_id, args.file, args.start, end)
        except CitationError as exc:
            return _result({"error": exc.code, "detail": str(exc)})
        return _result({"file": args.file, "start": args.start, "end": end, "lines": lines})

    def _subgraph(self, args: GetFeatureSubgraphArgs) -> str:
        feature = self.db.get(Feature, args.feature_id)
        if feature is None or feature.repo_id != self.repo_id:
            return _result({"error": "feature_not_found", "detail": "No such feature here."})
        rows = self.db.execute(
            select(Symbol, RepoFile.path, FeatureSymbol.depth)
            .join(FeatureSymbol, FeatureSymbol.symbol_id == Symbol.id)
            .join(RepoFile, RepoFile.id == Symbol.file_id)
            .where(FeatureSymbol.feature_id == feature.id)
            .order_by(FeatureSymbol.depth, Symbol.id)
        ).all()
        ids = {sym.id: sym.qualname for sym, _, _ in rows}
        edges = self.db.scalars(
            select(CallEdge)
            .where(CallEdge.repo_id == self.repo_id, CallEdge.caller_id.in_(ids))
            .order_by(CallEdge.call_line, CallEdge.id)
        ).all()
        return _result(
            {
                "feature_id": feature.id,
                "nodes": [
                    {
                        "qualname": sym.qualname,
                        "path": path,
                        "start_line": sym.start_line,
                        "end_line": sym.end_line,
                        "depth": depth,
                    }
                    for sym, path, depth in rows
                ],
                "edges": [
                    {
                        "caller": ids[e.caller_id],
                        "callee": ids.get(e.callee_id) if e.callee_id else None,
                        "callee_text": e.callee_text,
                        "line": e.call_line,
                    }
                    for e in edges
                ],
            }
        )

    # the writing tool --------------------------------------------------------------------

    def _record_score(self, args: RecordScoreArgs) -> str:
        if self.answer is None:
            raise AttemptFailed("not_scoring", "record_score is not available when asking")
        if args.answer_id != self.answer.id:
            raise AttemptFailed(
                "wrong_answer", f"record_score may only score answer {self.answer.id}"
            )
        if self.recorded is not None:  # the first score stands; a second call changes nothing
            return _result({"error": "already_recorded", "detail": "The score is recorded."})
        try:
            check_quote(args.evidence_quote, self.answer_text)
            cite = resolve_cite(self.db, self.repo_id, args.evidence_cite)
        except ScoreCheckFailed as exc:
            raise AttemptFailed(exc.code, str(exc)) from exc
        self.answer.band = Band(args.band.value)
        self.answer.evidence_quote = verbatim_quote(args.evidence_quote, self.answer_text)
        self.answer.evidence_cite = cite.as_json()
        self.answer.scored_by_model_at = utcnow()
        self.recorded = cite
        return _result({"recorded": True, "answer_id": self.answer.id})


def _result(data: dict[str, Any]) -> str:
    return wrap_untrusted("repo_data", json.dumps(data, ensure_ascii=False))


def _first_error(exc: ValidationError) -> str:
    err = exc.errors()[0]
    loc = ".".join(str(p) for p in err.get("loc", ()))
    return f"{loc}: {err.get('msg', 'invalid')}" if loc else str(err.get("msg", "invalid"))
