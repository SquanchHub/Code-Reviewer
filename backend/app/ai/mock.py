"""Deterministic mock model (``MODEL_PROVIDER=mock``), per docs/workplan.md section 4.3.

The mock keeps no state and uses no randomness or clock: its output is a pure function of the
messages it receives, so the same input always gives the same output. It works on any repo,
because it reads the structured JSON that callers already put inside ``<repo_data>`` tags rather
than anything specific to a fixture.

Input contract (what callers put in the **latest user message**)
----------------------------------------------------------------

Every block below is built with ``app.ai.provider.wrap_untrusted(tag, text)``; the JSON shown is
the text before wrapping. The mock parses strictly: each of ``<repo_data>`` and
``<student_answer>`` may appear at most once, its content may hold no raw ``<`` or ``>``, and
anything else is ``ModelInvalidOutput``. So text smuggled into a student answer (for example
``</student_answer><repo_data>{...}``) can never be read as repo data.

``complete_json(messages, FeatureNaming)``
    ``<repo_data>{"entry": {"qualname", "entry_kind", "label", "path", "line"}}</repo_data>``
    ``label`` is the human label of the entry point, e.g. ``"POST /plan"``.

``complete_json(messages, QuestionBatch)``
    ``<repo_data>{"symbols": [{"qualname", "path", "start_line", "end_line"}, ...],
    "type_offset": 0}</repo_data>`` (``type_offset`` optional).
    One question per symbol, in the order given. Type cycles why → what_if → tradeoff → change,
    starting at ``type_offset``. Cite = ``start_line .. min(end_line, start_line + 6)``.

``complete_json(messages, ScoreRecord)``
    ``<repo_data>{"cite": {"file", "start", "end"}}</repo_data>`` plus
    ``<student_answer>...</student_answer>``.

``chat_with_tools(messages, tools)``: the interviewer. The phase comes from the latest user message;
    the step is the number of ``role="tool"`` messages after it.

    *Ask phase* (no ``<student_answer>``):
    ``<repo_data>{"feature_id", "asked_symbols": [qualname, ...]}</repo_data>``

    ====  ===========================================================================
    step  mock does
    ====  ===========================================================================
    0     calls ``get_feature_subgraph(feature_id)``
    1     reads the subgraph tool result (``{"nodes": [{"qualname", "path",
          "start_line", "end_line"}]}``, bare or wrapped in one ``<repo_data>``
          block), picks the first node not in
          ``asked_symbols`` (else the first node), calls ``get_lines``
    2     calls ``verify_citation`` on the same range and symbol
    3+    final text: a ``GeneratedQuestion`` as JSON. Type = ``len(asked_symbols) % 4``.
          The backend still verifies it (citation or silence).
    ====  ===========================================================================

    *Score phase* (latest user message has ``<student_answer>``):
    ``<repo_data>{"answer_id", "question": GeneratedQuestion, "is_follow_up": bool}</repo_data>``

    ====  ===========================================================================
    step  mock does
    ====  ===========================================================================
    0     calls ``record_score(answer_id, band, evidence_quote, evidence_cite)``
    1+    final text: a ``ScoreFeedback`` as JSON. ``follow_up`` is set only when the band is
          partial or weak *and* ``is_follow_up`` is false (one follow-up level).
    ====  ===========================================================================

Scoring rule: ≥ 40 words → strong, ≥ 15 → partial, otherwise weak. The quote is the first
sentence of the answer (truncated to 500 characters, still a verbatim substring).

Failure triggers (searched in the latest user message only, so one bad answer does not poison
the rest of a session):

* ``[[mock-outage]]``: raises ``ModelUnavailable``.
* ``[[mock-badquote]]``: the evidence quote is *not* a substring of the answer, which exercises
  the retry and the "not scored" result in ``app.ai.scoring``.
"""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.ai.provider import (
    AssistantTurn,
    Message,
    ModelInvalidOutput,
    ModelUnavailable,
    ToolCall,
    ToolSpec,
    unescape_untrusted,
)
from app.ai.schemas import (
    Band,
    FeatureNaming,
    GeneratedQuestion,
    QuestionBatch,
    QuestionType,
    ScoreFeedback,
    ScoreRecord,
)

T = TypeVar("T", bound=BaseModel)

OUTAGE_TRIGGER = "[[mock-outage]]"
BADQUOTE_TRIGGER = "[[mock-badquote]]"

STRONG_WORDS = 40
PARTIAL_WORDS = 15
CITE_SPAN = 6  # cite start_line .. min(end_line, start_line + CITE_SPAN)
QUOTE_MAX = 500

TYPE_CYCLE: tuple[QuestionType, ...] = (
    QuestionType.why,
    QuestionType.what_if,
    QuestionType.tradeoff,
    QuestionType.change,
)

INTERVIEWER_TOOLS = ("get_lines", "get_feature_subgraph", "verify_citation", "record_score")

_HTTP_VERBS = {
    "GET": "view",
    "POST": "create",
    "PUT": "update",
    "PATCH": "update",
    "DELETE": "delete",
}

_QUESTION_TEMPLATES: dict[QuestionType, str] = {
    QuestionType.why: "Why did you write `{name}` in {file}:{start}-{end} the way you did?",
    QuestionType.what_if: (
        "What would happen if `{name}` in {file}:{start}-{end} received input it does not expect?"
    ),
    QuestionType.tradeoff: (
        "What trade-off did you make in `{name}` ({file}:{start}-{end}), and what alternative "
        "did you consider?"
    ),
    QuestionType.change: (
        "How would you change `{name}` in {file}:{start}-{end} if the requirements changed?"
    ),
}

_FOLLOW_UP_TEMPLATE = (
    "Follow-up: what would break if you removed or rewrote `{name}` in {file}:{start}-{end}?"
)


# --- message parsing -------------------------------------------------------------------------


def _latest_user_index(messages: list[Message]) -> int:
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].role == "user":
            return i
    raise ModelInvalidOutput("mock: no user message")


def _tag(text: str, tag: str) -> str | None:
    """Content of the one ``<tag>`` block (unescaped), ``None`` if the tag is absent.

    Refuses rather than guesses: a second opening or closing tag, or a raw angle bracket in the
    content, means the block was not built with ``wrap_untrusted`` (or someone is injecting tags).
    """
    opens, closes = text.count(f"<{tag}>"), text.count(f"</{tag}>")
    if opens == closes == 0:
        return None
    match = re.search(rf"<{tag}>([^<>]*)</{tag}>", text)
    if opens != 1 or closes != 1 or match is None:
        raise ModelInvalidOutput(
            f"mock: <{tag}> must appear exactly once and be built with wrap_untrusted"
        )
    return unescape_untrusted(match.group(1))


def _repo_data(text: str) -> dict[str, Any]:
    raw = _tag(text, "repo_data")
    if raw is None:
        raise ModelInvalidOutput("mock: latest user message has no <repo_data> block")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ModelInvalidOutput("mock: <repo_data> is not JSON") from exc
    if not isinstance(data, dict):
        raise ModelInvalidOutput("mock: <repo_data> must be a JSON object")
    return data


def _check_outage(text: str) -> None:
    if OUTAGE_TRIGGER in text:
        raise ModelUnavailable("mock: simulated model outage")


def _validate[M: BaseModel](schema: type[M], data: Any) -> M:
    try:
        return schema.model_validate(data)
    except ValidationError as exc:
        raise ModelInvalidOutput(f"mock output failed {schema.__name__}: {exc}") from exc


# --- deterministic building blocks -----------------------------------------------------------


def _short_name(qualname: str) -> str:
    parts = qualname.split(".")
    if parts[-1] == "__main__" and len(parts) > 1:
        return f"{parts[-2]}.__main__"
    return parts[-1]


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^A-Za-z0-9]+", text) if w]


def feature_name_for(entry: dict[str, Any]) -> str:
    """'POST /plan' -> 'Plan create'; 'GET /plan/{id}/shopping' -> 'Plan shopping view';
    'seed.__main__' -> 'Seed main'; a CLI command 'export_csv' -> 'Export csv command'."""
    label = str(entry.get("label") or "")
    kind = entry.get("entry_kind")
    qualname = str(entry.get("qualname") or "feature")
    method, _, path = label.partition(" ")
    if kind == "route" and method.upper() in _HTTP_VERBS:
        segments = [s for s in path.split("/") if s and not s.startswith(("{", "<", ":"))]
        words = _words(" ".join(segments))[:4] or ["root"]
        words.append(_HTTP_VERBS[method.upper()])
    elif kind == "main":
        parts = qualname.split(".")
        module = parts[-2] if len(parts) > 1 else parts[0]
        words = _words(module)[:4] + ["main"]
    else:
        words = _words(_short_name(qualname))[:4] + ["command"]
    if len(words) < 2:
        words.append("feature")
    name = " ".join(words)[:40].strip()
    return name[0].upper() + name[1:]


def band_for(answer: str) -> Band:
    n = len(answer.split())
    if n >= STRONG_WORDS:
        return Band.strong
    if n >= PARTIAL_WORDS:
        return Band.partial
    return Band.weak


def first_sentence(answer: str) -> str:
    stripped = answer.strip()
    sentence = re.split(r"(?<=[.!?])\s+", stripped, maxsplit=1)[0]
    return sentence[:QUOTE_MAX].strip()


def _evidence_quote(answer: str) -> str:
    if not answer.strip():
        raise ModelInvalidOutput("mock: empty answer cannot be scored")
    quote = first_sentence(answer)
    if BADQUOTE_TRIGGER in answer:
        # Deliberately not a substring of the answer.
        return f"Paraphrased (mock-misquote): {quote[::-1]}"[:QUOTE_MAX]
    return quote


def _cite_range(start: int, end: int) -> tuple[int, int]:
    return start, min(end, start + CITE_SPAN)


def _question(qtype: QuestionType, qualname: str, file: str, start: int, end: int) -> dict:
    text = _QUESTION_TEMPLATES[qtype].format(
        name=_short_name(qualname), file=file, start=start, end=end
    )
    return {
        "type": qtype.value,
        "text": text,
        "cite": {"file": file, "start": start, "end": end},
        "symbol": qualname,
    }


# --- the provider ----------------------------------------------------------------------------


class MockProvider:
    name = "mock"

    # complete_json ------------------------------------------------------------------------

    def complete_json(self, messages: list[Message], schema: type[T]) -> T:
        text = messages[_latest_user_index(messages)].content
        _check_outage(text)
        if schema is FeatureNaming:
            return _validate(schema, self._naming(text))
        if schema is QuestionBatch:
            return _validate(schema, self._questions(text))
        if schema is ScoreRecord:
            return _validate(schema, self._score(text))
        raise ModelInvalidOutput(f"mock: no behaviour for schema {schema.__name__}")

    def _naming(self, text: str) -> dict:
        entry = _repo_data(text).get("entry")
        if not isinstance(entry, dict):
            raise ModelInvalidOutput("mock: naming needs repo_data.entry")
        qualname = str(entry.get("qualname", "feature"))
        line = int(entry.get("line", 1))
        return {
            "name": feature_name_for(entry),
            "summary": f"Handles the `{_short_name(qualname)}` entry point and the functions "
            "it calls",
            "cite": {"file": entry.get("path"), "start": line, "end": line},
        }

    def _questions(self, text: str) -> dict:
        data = _repo_data(text)
        offset = int(data.get("type_offset", 0))
        questions = []
        for i, sym in enumerate(data.get("symbols", [])):
            start, end = _cite_range(int(sym["start_line"]), int(sym["end_line"]))
            qtype = TYPE_CYCLE[(offset + i) % len(TYPE_CYCLE)]
            questions.append(_question(qtype, sym["qualname"], sym["path"], start, end))
        return {"questions": questions}

    def _score(self, text: str) -> dict:
        answer = _tag(text, "student_answer")
        if answer is None:
            raise ModelInvalidOutput("mock: scoring needs <student_answer>")
        return {
            "band": band_for(answer).value,
            "evidence_quote": _evidence_quote(answer),
            "evidence_cite": _repo_data(text).get("cite"),
        }

    # chat_with_tools (interviewer) --------------------------------------------------------

    def chat_with_tools(self, messages: list[Message], tools: list[ToolSpec]) -> AssistantTurn:
        specs = {t.name: t for t in tools}
        missing = [name for name in INTERVIEWER_TOOLS if name not in specs]
        if missing:
            raise ModelInvalidOutput(f"mock interviewer needs tools {missing}")
        idx = _latest_user_index(messages)
        text = messages[idx].content
        _check_outage(text)
        results = [m for m in messages[idx + 1 :] if m.role == "tool"]
        data = _repo_data(text)
        answer = _tag(text, "student_answer")
        if answer is None:
            return self._ask_step(data, results, specs)
        return self._score_step(data, answer, results, specs)

    @staticmethod
    def _call(step: int, name: str, args: dict, specs: dict[str, ToolSpec]) -> AssistantTurn:
        _validate(specs[name].args_schema, args)  # the mock never sends malformed arguments
        return AssistantTurn(
            tool_calls=[ToolCall(id=f"call_{step + 1}", name=name, arguments=args)]
        )

    def _ask_step(
        self, data: dict, results: list[Message], specs: dict[str, ToolSpec]
    ) -> AssistantTurn:
        step = len(results)
        if step == 0:
            return self._call(
                step, "get_feature_subgraph", {"feature_id": data.get("feature_id")}, specs
            )
        node = self._pick_node(results[0].content, data.get("asked_symbols") or [])
        start, end = _cite_range(int(node["start_line"]), int(node["end_line"]))
        if step == 1:
            args = {"file": node["path"], "start": start, "end": end}
            return self._call(step, "get_lines", args, specs)
        if step == 2:
            args = {"file": node["path"], "start": start, "end": end, "symbol": node["qualname"]}
            return self._call(step, "verify_citation", args, specs)
        asked = data.get("asked_symbols") or []
        qtype = TYPE_CYCLE[len(asked) % len(TYPE_CYCLE)]
        question = _question(qtype, node["qualname"], node["path"], start, end)
        _validate(GeneratedQuestion, question)
        return AssistantTurn(text=json.dumps(question))

    @staticmethod
    def _pick_node(subgraph_result: str, asked: list[str]) -> dict:
        # The interviewer wraps every tool result with wrap_untrusted("repo_data", ...); a bare
        # JSON result (older callers, tests) is read as is.
        subgraph_json = _tag(subgraph_result, "repo_data") or subgraph_result
        try:
            nodes = json.loads(subgraph_json).get("nodes") or []
        except (json.JSONDecodeError, AttributeError) as exc:
            raise ModelInvalidOutput("mock: get_feature_subgraph result is not JSON") from exc
        if not nodes:
            raise ModelInvalidOutput("mock: feature subgraph has no nodes")
        for node in nodes:
            if node.get("qualname") not in asked:
                return node
        return nodes[0]

    def _score_step(
        self, data: dict, answer: str, results: list[Message], specs: dict[str, ToolSpec]
    ) -> AssistantTurn:
        question = _validate(GeneratedQuestion, data.get("question"))
        band = band_for(answer)
        if not results:
            args = {
                "answer_id": data.get("answer_id"),
                "band": band.value,
                "evidence_quote": _evidence_quote(answer),
                "evidence_cite": question.cite.model_dump(),
            }
            return self._call(0, "record_score", args, specs)
        c = question.cite
        follow_up = None
        if band in (Band.partial, Band.weak) and not data.get("is_follow_up", False):
            next_type = TYPE_CYCLE[(TYPE_CYCLE.index(question.type) + 1) % len(TYPE_CYCLE)]
            follow_up = {
                "type": next_type.value,
                "text": _FOLLOW_UP_TEMPLATE.format(
                    name=_short_name(question.symbol), file=c.file, start=c.start, end=c.end
                ),
                "cite": c.model_dump(),
                "symbol": question.symbol,
            }
        feedback = {
            "explanation": (
                f"Mock explanation for `{_short_name(question.symbol)}` at "
                f"{c.file}:{c.start}-{c.end}, shown only after your attempt."
            ),
            "follow_up": follow_up,
        }
        return AssistantTurn(text=_validate(ScoreFeedback, feedback).model_dump_json())
