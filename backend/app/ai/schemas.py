"""Pydantic schemas for every structured model output and tool argument.

Every model call returns JSON that is validated against one of these models before the
application acts on it (spec: AI pipeline, "Structured output"). Validation here covers shape,
enums and the length/character limits the spec names. Checks that need the database or the
student's answer (citation resolves, quote is a substring of the answer) live in code that
runs after validation: ``app.graph.citations`` and ``app.ai.scoring``.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator


class _Strict(BaseModel):
    """Base for model-facing schemas: unknown fields are rejected, strings are stripped."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


# --- enums -----------------------------------------------------------------------------------


class Band(StrEnum):
    """Score band. Same values as ``answers.band`` / ``mastery.band`` in the data model."""

    strong = "strong"
    partial = "partial"
    weak = "weak"
    not_yet = "not_yet"


class QuestionType(StrEnum):
    """Question types the generator may produce (spec: question generation prompt).

    ``trace`` exists in the ``questions.type`` column for the stretch Runtime Tracer; it is
    produced by deterministic code, never by the model, so it is not accepted here.
    """

    why = "why"
    what_if = "what_if"
    tradeoff = "tradeoff"
    change = "change"


# --- shared pieces ---------------------------------------------------------------------------

# A dotted Python name: module path, class and function, e.g. "api.routes.create_plan" or
# "seed.__main__". Letters, digits and underscores only, separated by dots.
_SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$")


def _check_relative_path(v: str) -> str:
    if v.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", v):
        raise ValueError("file must be a path relative to the repo root")
    if ".." in re.split(r"[/\\]", v):
        raise ValueError("file must not contain '..'")
    if any(ord(c) < 32 for c in v):
        raise ValueError("file must not contain control characters")
    return v


def _check_symbol(v: str) -> str:
    if not _SYMBOL_RE.match(v):
        raise ValueError("symbol must be a dotted Python name")
    return v


RelPath = Annotated[str, Field(min_length=1, max_length=512), AfterValidator(_check_relative_path)]
Symbol = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_check_symbol)]
LineNo = Annotated[int, Field(ge=1)]


class _LineRange(_Strict):
    file: RelPath
    start: LineNo
    end: LineNo

    @field_validator("end")
    @classmethod
    def _end_after_start(cls, v: int, info) -> int:
        start = info.data.get("start")
        if start is not None and v < start:
            raise ValueError("end must be >= start")
        return v


class Cite(_LineRange):
    """A file:line range inside the uploaded repo. Lines are 1-based and inclusive."""


# --- feature naming --------------------------------------------------------------------------

# Feature names: letters, digits, spaces and a little punctuation; no markup, no newlines.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &/'\-]*$")


class FeatureNaming(_Strict):
    """Output of the feature-naming call. Only ``name`` and ``summary`` are stored.

    The model cannot change graph membership: this schema has no field for it.
    """

    name: str = Field(min_length=3, max_length=40)
    summary: str = Field(min_length=10, max_length=200)
    cite: Cite  # the entry point (prompt: "Cite the entry point")

    @field_validator("name")
    @classmethod
    def _name_words(cls, v: str) -> str:
        if not _NAME_RE.match(v):
            raise ValueError("name may contain only letters, digits, spaces and & / ' -")
        words = v.split()
        if not 2 <= len(words) <= 5:
            raise ValueError("name must be 2 to 5 words")
        return " ".join(words)

    @field_validator("summary")
    @classmethod
    def _one_sentence(cls, v: str) -> str:
        if "\n" in v or "\r" in v:
            raise ValueError("summary must be a single line")
        if "<" in v or ">" in v:
            raise ValueError("summary must not contain markup")
        # One sentence: no sentence terminator followed by more text.
        if re.search(r"[.!?]\s+\S", v):
            raise ValueError("summary must be one sentence")
        return v


# --- question generation ---------------------------------------------------------------------


class GeneratedQuestion(_Strict):
    """One reviewer-style question. Shown only if the backend verifies ``cite`` + ``symbol``."""

    type: QuestionType
    text: str = Field(min_length=10, max_length=400)
    cite: Cite
    symbol: Symbol


class QuestionBatch(_Strict):
    """Output of the question-generation call for one feature."""

    questions: list[GeneratedQuestion] = Field(max_length=50)


# --- scoring ---------------------------------------------------------------------------------


class ScoreRecord(_Strict):
    """A band with evidence. ``evidence_quote`` must be a verbatim substring of the student's
    answer; that check runs in ``app.ai.scoring`` because the schema cannot see the answer."""

    band: Band
    evidence_quote: str = Field(min_length=1, max_length=500)
    evidence_cite: Cite


class ScoreFeedback(_Strict):
    """Interviewer's final message after ``record_score``: the explanation (unlocked only after
    the attempt) and an optional single follow-up question."""

    explanation: str = Field(min_length=1, max_length=1500)
    follow_up: GeneratedQuestion | None = None


# --- interviewer tool arguments --------------------------------------------------------------


class GetLinesArgs(_LineRange):
    """``get_lines(file, start, end)``: read-only."""


class GetFeatureSubgraphArgs(_Strict):
    """``get_feature_subgraph(feature_id)``: read-only."""

    feature_id: int = Field(ge=1)


class VerifyCitationArgs(_LineRange):
    """``verify_citation(file, start, end, symbol)``: read-only."""

    symbol: Symbol


class RecordScoreArgs(_Strict):
    """``record_score(answer_id, band, evidence)``: the only writing tool. The tool
    implementation (A-4) refuses any ``answer_id`` other than the one being scored."""

    answer_id: int = Field(ge=1)
    band: Band
    evidence_quote: str = Field(min_length=1, max_length=500)
    evidence_cite: Cite


TOOL_ARGS: dict[str, type[_Strict]] = {
    "get_lines": GetLinesArgs,
    "get_feature_subgraph": GetFeatureSubgraphArgs,
    "verify_citation": VerifyCitationArgs,
    "record_score": RecordScoreArgs,
}
