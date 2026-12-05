"""Checks on a score before it is stored (spec: AI pipeline, "Output schema and checks").

The schema (``RecordScoreArgs``) already limits the band to the enum and the lengths. What it
can't see is the student's answer and the repo, so the checks that need them live here:

* the evidence quote is a verbatim substring of the stored answer text, and
* the evidence cite resolves to real lines of a file in the session's repo.

A failed check fails the attempt. The interviewer retries once; a second failure leaves the
answer "not scored" (``answers.band IS NULL``, workplan F6) with ``NOT_SCORED_EXPLANATION``.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.provider import unescape_untrusted
from app.ai.schemas import Cite
from app.graph.citations import CitationError, get_lines
from app.models import RepoFile

# Returned as the explanation of a not-scored answer: the frontend types `explanation` as a
# plain string, so it is never null (workplan §4.4).
NOT_SCORED_EXPLANATION = (
    "Viva couldn't score this answer reliably, so it is marked not scored and has no band. "
    "Your answer is saved. You can flag it for an instructor to review."
)
# A score passed every check, but the model's explanation didn't arrive or was malformed.
FEEDBACK_UNAVAILABLE = (
    "Your answer was scored, but the reviewer's explanation didn't come through. Compare your "
    "answer with the cited lines, and flag the score if it looks wrong."
)


class ScoreCheckFailed(Exception):
    """A record_score call that must not be stored. ``code`` is a stable snake_case reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ResolvedCite:
    file_id: int
    path: str
    start: int
    end: int

    def as_json(self) -> dict:
        return {"file_id": self.file_id, "path": self.path, "start": self.start, "end": self.end}


def quote_is_verbatim(quote: str, answer: str) -> bool:
    """True if ``quote`` (as sent, or with wrap_untrusted's escaping undone) is in ``answer``."""
    if not quote.strip():
        return False
    return quote in answer or unescape_untrusted(quote) in answer


def verbatim_quote(quote: str, answer: str) -> str:
    """The form of ``quote`` that appears in ``answer`` (call after check_quote)."""
    return quote if quote in answer else unescape_untrusted(quote)


def check_quote(quote: str, answer: str) -> None:
    if not quote_is_verbatim(quote, answer):
        raise ScoreCheckFailed("quote_not_verbatim", "evidence_quote is not in the answer")


def resolve_cite(db: Session, repo_id: int, cite: Cite) -> ResolvedCite:
    """The cite's file and range in this repo, or ScoreCheckFailed."""
    try:
        get_lines(db, repo_id, cite.file, cite.start, cite.end)
    except CitationError as exc:
        raise ScoreCheckFailed("cite_unresolved", str(exc)) from exc
    file = db.execute(
        select(RepoFile.id, RepoFile.path).where(
            RepoFile.repo_id == repo_id, RepoFile.path == cite.file
        )
    ).first()
    if file is None:  # get_lines normalizes the path; require the stored spelling
        raise ScoreCheckFailed("cite_unresolved", f"No file {cite.file!r} in this repo.")
    return ResolvedCite(file.id, file.path, cite.start, cite.end)
