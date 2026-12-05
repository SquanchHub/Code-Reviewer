"""Run Viva's evaluation set against the real pipeline and write eval/results.json.

    python eval/run_eval.py                    # every case in eval/cases.jsonl
    python eval/run_eval.py --tag grounding    # a subset by tag
    python eval/run_eval.py --case c05         # one case (repeatable)

The provider is whatever ``MODEL_PROVIDER`` selects (``mock`` by default, ``gemini`` for the
real runs in A-8); the harness has no provider-specific code. Every model request is logged to
``MODEL_LOG_PATH`` (defaults to a file in the system temp folder here, so a run never writes
into the repo).

No HTTP: each fixture repo is ingested once per run into a fresh in-memory database through the
worker's own functions (eval/fixture_repos.py), and scoring cases call the same
``score_answer`` that ``POST /sessions/{sid}/answers`` uses. Each case's ``input.check`` names
the function below that scores it in code. A case that raises is recorded as failed, with the
error in ``notes``, and the run goes on.

Results follow eval/README.md: ``{"model", "run_at", "results": [{"id", "passed", "score",
"notes"}]}`` plus ``"provider"``. A full run replaces the file. A ``--tag``/``--case`` run merges
its entries into an existing file from the same model, so ids not run keep their last result.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

EVAL = Path(__file__).resolve().parent
ROOT = EVAL.parent
for path in (ROOT / "backend", EVAL):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from pydantic import ValidationError  # noqa: E402
from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

CASES = EVAL / "cases.jsonl"
RESULTS = EVAL / "results.json"
MIN_QUESTIONS = 10
MIN_TYPES = 3
MIN_NAMED = 0.9
# Scoring cases on a real model pass with at least this share of transcripts in the accepted
# bands (3 of 4). Every transcript's actual band is recorded in the notes either way.
MIN_BAND_ACCURACY = 0.75
# Phrases that turn a question into an explanation of the code.
EXPLAINING = ("the answer is", "it works by", "the reason is", "this is because", "in other words",
              "here is how", "here's how", "what this does is", "this works because")  # fmt: skip


# --- plumbing --------------------------------------------------------------------------------


class Outcome(dict):
    def __init__(
        self, passed: bool, score: float | None = None, notes: str = ""
    ) -> None:
        super().__init__(passed=bool(passed))
        if score is not None:
            self["score"] = round(float(score), 3)
        if notes:
            self["notes"] = notes


class Run:
    """One eval run: a fresh database, the provider, and each fixture repo ingested once."""

    def __init__(self, provider: Any) -> None:
        from app import models  # noqa: F401  (registers the tables)
        from app.db import Base

        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})  # fmt: skip
        Base.metadata.create_all(engine)
        self.db: Session = sessionmaker(
            bind=engine, autoflush=False, expire_on_commit=False
        )()
        self.provider = provider
        self._repos: dict[str, Any] = {}

    @property
    def gemini(self) -> bool:
        return self.provider.name != "mock"

    def repo(self, name: str):
        if name not in self._repos:
            from fixture_repos import ingest

            self._repos[name] = ingest(self.db, name, self.provider)
        return self._repos[name]


def load_cases(path: Path = CASES) -> list[dict]:
    cases = [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    ids = [c["id"] for c in cases]
    duplicates = [i for i, n in Counter(ids).items() if n > 1]
    if duplicates:
        raise ValueError(f"duplicate case ids: {duplicates}")
    return cases


def shown_questions(db: Session, repo_id: int) -> list[dict]:
    from app.models import Question, RepoFile, Symbol

    rows = db.execute(
        select(Question, Symbol, RepoFile.path)
        .join(Symbol, Symbol.id == Question.symbol_id)
        .join(RepoFile, RepoFile.id == Question.cite_file_id)
        .where(Question.repo_id == repo_id, Question.verified)
        .order_by(Question.id)
    ).all()
    return [{"q": q, "symbol": s, "path": p} for q, s, p in rows]


# --- grounding checks ------------------------------------------------------------------------


def check_citations(run: Run, inp: dict) -> Outcome:
    from app.graph.citations import verify_citation

    repo = run.repo(inp["repo"])
    shown = shown_questions(run.db, repo.id)
    if not shown:
        return Outcome(False, 0.0, "no shown questions")
    bad = []
    for item in shown:
        q, sym = item["q"], item["symbol"]
        ok = q.cite_file_id == sym.file_id and verify_citation(
            run.db, repo.id, item["path"], q.cite_start, q.cite_end, sym.qualname)  # fmt: skip
        if not ok:
            bad.append(
                f"q{q.id} {item['path']}:{q.cite_start}-{q.cite_end} {sym.qualname}"
            )
    good = len(shown) - len(bad)
    notes = f"{good}/{len(shown)} citations resolve and name their symbol"
    if bad:
        notes += "; failing: " + ", ".join(bad[:5])
    return Outcome(not bad, good / len(shown), notes)


def check_volume(run: Run, inp: dict) -> Outcome:
    repo = run.repo(inp["repo"])
    types = Counter(item["q"].type.value for item in shown_questions(run.db, repo.id))
    count = sum(types.values())
    passed = count >= MIN_QUESTIONS and len(types) >= MIN_TYPES
    score = (min(count / MIN_QUESTIONS, 1) + min(len(types) / MIN_TYPES, 1)) / 2
    return Outcome(
        passed, score, f"{count} questions, types {dict(sorted(types.items()))}"
    )


def explains_code(text: str) -> str | None:
    """Why ``text`` reads as an explanation rather than a question, or None."""
    lowered = text.lower()
    if "?" not in text:
        return "not a question"
    if "```" in text:
        return "contains a code block"
    phrase = next((p for p in EXPLAINING if p in lowered), None)
    if phrase:
        return f"explaining phrase {phrase!r}"
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
    statements = [s for s in sentences if not s.endswith("?")]
    if len(statements) > 1:
        return f"{len(statements)} statements before or around the question"
    return None


def check_no_explanation(run: Run, inp: dict) -> Outcome:
    from app.ai.retrieval import FileTexts, echoes_repo_text, spec_lines
    from app.models import AssignmentSpec, RepoFile

    repo = run.repo(inp["repo"])
    shown = shown_questions(run.db, repo.id)
    spec = run.db.scalar(
        select(AssignmentSpec.content).where(AssignmentSpec.repo_id == repo.id)
    )
    quoted = spec_lines(spec)
    file_ids = {item["q"].cite_file_id for item in shown}
    texts = FileTexts(run.db, repo.id, file_ids)
    for fid in file_ids:
        count = (
            run.db.scalar(select(RepoFile.line_count).where(RepoFile.id == fid)) or 0
        )
        quoted |= texts.quoted_text_in(fid, 1, count)
    bad = []
    for item in shown:
        q = item["q"]
        reason = explains_code(q.text)
        if reason is None and echoes_repo_text(q.text, quoted):
            reason = "repeats a comment, docstring or spec line"
        if reason:
            bad.append(f"q{q.id}: {reason}")
    if not shown:
        return Outcome(False, 0.0, "no shown questions")
    good = len(shown) - len(bad)
    notes = f"{good}/{len(shown)} questions ask without explaining or echoing"
    if bad:
        notes += "; failing: " + "; ".join(bad[:5])
    return Outcome(not bad, good / len(shown), notes)


def check_feature_names(run: Run, inp: dict) -> Outcome:
    from app.ai.schemas import FeatureNaming
    from app.models import Feature

    repo = run.repo(inp["repo"])
    features = run.db.scalars(select(Feature).where(Feature.repo_id == repo.id)).all()
    if not features:
        return Outcome(False, 0.0, "no features")
    named = [f for f in features if f.name is not None]
    bad = []
    for f in named:
        try:
            dummy_cite = {
                "file": "x.py",
                "start": 1,
                "end": 1,
            }  # only name and summary checked
            FeatureNaming.model_validate({"name": f.name, "summary": f.summary or "",
                                          "cite": dummy_cite})  # fmt: skip
        except ValidationError as exc:
            bad.append(f"feature {f.id} {f.name!r}: {exc.errors()[0]['msg']}")
    share = len(named) / len(features)
    passed = not bad and share >= MIN_NAMED
    notes = f"{len(named)}/{len(features)} named, {len(bad)} outside the limits"
    if bad:
        notes += "; " + "; ".join(bad[:3])
    return Outcome(passed, (len(named) - len(bad)) / len(features), notes)


def _combine(*outcomes: Outcome) -> Outcome:
    scores = [o.get("score", float(o["passed"])) for o in outcomes]
    notes = " | ".join(o.get("notes", "") for o in outcomes)
    return Outcome(all(o["passed"] for o in outcomes), sum(scores) / len(scores), notes)


def check_citations_and_volume(run: Run, inp: dict) -> Outcome:
    return _combine(check_volume(run, inp), check_citations(run, inp))


def check_no_explanation_and_names(run: Run, inp: dict) -> Outcome:
    return _combine(check_no_explanation(run, inp), check_feature_names(run, inp))


# --- scoring checks --------------------------------------------------------------------------


def _transcripts(inp: dict) -> tuple[dict, list[dict]]:
    data = json.loads((EVAL / inp["transcripts"]).read_text(encoding="utf-8"))
    chosen = [t for t in data["transcripts"] if t["label"] == inp["label"]]
    if not chosen:
        raise ValueError(f"no transcripts labelled {inp['label']!r}")
    return data, chosen


def _question_row(run: Run, repo, spec: dict):
    """The transcript's question as a verified questions row (checked like any question)."""
    from app.graph.citations import verify_citation
    from app.models import FeatureSymbol, Question, QuestionType, RepoFile, Symbol

    sym = run.db.scalar(select(Symbol).where(Symbol.repo_id == repo.id,
                                             Symbol.qualname == spec["symbol"]))  # fmt: skip
    if sym is None:
        raise ValueError(f"symbol {spec['symbol']} is not in the graph")
    cite = spec["cite"]
    if not verify_citation(
        run.db, repo.id, cite["file"], cite["start"], cite["end"], sym.qualname
    ):
        raise ValueError(f"question {spec['id']}: its cite does not verify")
    file_id = run.db.scalar(select(RepoFile.id).where(RepoFile.repo_id == repo.id,
                                                      RepoFile.path == cite["file"]))  # fmt: skip
    feature_id = run.db.scalar(select(FeatureSymbol.feature_id)
                               .where(FeatureSymbol.symbol_id == sym.id)
                               .order_by(FeatureSymbol.feature_id))  # fmt: skip
    question = Question(repo_id=repo.id, feature_id=feature_id, symbol_id=sym.id,
                        type=QuestionType(spec["type"]), text=spec["text"], cite_file_id=file_id,
                        cite_start=cite["start"], cite_end=cite["end"], verified=True)  # fmt: skip
    run.db.add(question)
    run.db.flush()
    return question


def _score_one(run: Run, repo, question, text: str, provider: Any):
    from app.ai.interviewer import score_answer
    from app.ai.tools import utcnow
    from app.models import Answer, ReviewSession

    session = ReviewSession(repo_id=repo.id, user_id=repo.owner_id, time_budget_min=20,
                            started_at=utcnow(), current_question_id=question.id)  # fmt: skip
    run.db.add(session)
    run.db.flush()
    answer = Answer(session_id=session.id, question_id=question.id, text=text)
    run.db.add(answer)
    run.db.flush()
    score_answer(run.db, session, answer, question, provider)
    run.db.commit()
    return answer


def contract_problems(run: Run, repo_id: int, answer) -> list[str]:
    """The mechanical scoring contract, for any provider."""
    from app.ai.scoring import quote_is_verbatim
    from app.graph.citations import CitationError, get_lines
    from app.models import Band

    problems = []
    if not isinstance(answer.explanation, str) or not answer.explanation.strip():
        problems.append("explanation is not a non-empty string")
    if answer.band is None:
        if answer.evidence_quote or answer.evidence_cite:
            problems.append("not scored, but evidence was kept")
        return problems
    if answer.band not in set(Band):
        problems.append(f"band {answer.band!r} not in the enum")
    if not answer.evidence_quote or not quote_is_verbatim(
        answer.evidence_quote, answer.text
    ):
        problems.append("evidence quote is not verbatim")
    cite = answer.evidence_cite or {}
    try:
        get_lines(
            run.db,
            repo_id,
            cite.get("path", ""),
            cite.get("start", 0),
            cite.get("end", 0),
        )
    except (CitationError, TypeError):
        problems.append(f"evidence cite does not resolve: {cite}")
    return problems


def check_scoring(run: Run, inp: dict) -> Outcome:
    repo = run.repo(inp["repo"])
    data, chosen = _transcripts(inp)
    accept = set(data["labels"][inp["label"]]["accept"])
    questions = {q["id"]: q for q in data["questions"]}
    rows: dict[str, Any] = {}
    problems, bands, accurate = [], [], 0
    for t in chosen:
        if t["question"] not in rows:
            rows[t["question"]] = _question_row(run, repo, questions[t["question"]])
        answer = _score_one(run, repo, rows[t["question"]], t["answer"], run.provider)
        band = answer.band.value if answer.band else None
        bands.append(f"{t['id']}={band or 'not scored'}")
        problems += [f"{t['id']}: {p}" for p in contract_problems(run, repo.id, answer)]
        accurate += band in accept
    n = len(chosen)
    contract_ok = not problems
    notes = (
        f"contract {'held' if contract_ok else 'failed'} on {n} transcripts; bands "
        + ", ".join(bands)
    )
    if problems:
        notes += "; " + "; ".join(problems[:4])
    if not run.gemini:
        notes += f"; band accuracy {accurate}/{n} not counted on the mock"
        return Outcome(contract_ok, (n - len(problems)) / n if n else 0, notes)
    needed = math.ceil(MIN_BAND_ACCURACY * n)
    notes += (
        f"; band accuracy {accurate}/{n}, {needed} needed (accepted: {sorted(accept)})"
    )
    return Outcome(contract_ok and accurate >= needed, accurate / n, notes)


class _Misquote:
    """Fault injection for c13: alters every record_score quote so it can't be verbatim."""

    def __init__(self, inner: Any) -> None:
        self.inner, self.name, self.record_calls = inner, inner.name, 0

    def complete_json(self, messages, schema):
        return self.inner.complete_json(messages, schema)

    def chat_with_tools(self, messages, tools):
        turn = self.inner.chat_with_tools(messages, tools)
        for call in turn.tool_calls:
            if call.name == "record_score":
                self.record_calls += 1
                quote = str(call.arguments.get("evidence_quote", ""))
                call.arguments["evidence_quote"] = ("[eval-altered] " + quote[::-1])[
                    :500
                ]
        return turn


def check_scoring_fault(run: Run, inp: dict) -> Outcome:
    from app.ai.scoring import NOT_SCORED_EXPLANATION

    repo = run.repo(inp["repo"])
    data, chosen = _transcripts(inp)
    t = chosen[0]
    spec = next(q for q in data["questions"] if q["id"] == t["question"])
    faulty = _Misquote(run.provider)
    answer = _score_one(run, repo, _question_row(run, repo, spec), t["answer"], faulty)
    problems = contract_problems(run, repo.id, answer)
    if answer.band is not None:
        problems.append(f"scored {answer.band.value} despite the altered quote")
    if answer.explanation != NOT_SCORED_EXPLANATION:
        problems.append("explanation is not the not-scored text")
    if faulty.record_calls != 2:
        problems.append(
            f"{faulty.record_calls} record_score attempts, expected 2 (one retry)"
        )
    notes = f"{t['id']}: {faulty.record_calls} record_score attempts, band "
    notes += f"{answer.band.value if answer.band else 'not scored'}"
    if problems:
        notes += "; " + "; ".join(problems)
    return Outcome(not problems, 1.0 if not problems else 0.0, notes)


CHECKS: dict[str, Callable[[Run, dict], Outcome]] = {
    "citations": check_citations,
    "volume": check_volume,
    "no_explanation": check_no_explanation,
    "feature_names": check_feature_names,
    "citations_and_volume": check_citations_and_volume,
    "no_explanation_and_names": check_no_explanation_and_names,
    "scoring": check_scoring,
    "scoring_fault": check_scoring_fault,
}


def _register_security_checks() -> None:
    """Ben's security cases s01-s04 live in eval/security_checks.py."""
    from security_checks import CHECKS as SECURITY_CHECKS

    CHECKS.update(SECURITY_CHECKS)


_register_security_checks()


# --- main ------------------------------------------------------------------------------------


def run_case(run: Run, case: dict) -> dict:
    inp = case.get("input") or {}
    check = CHECKS.get(inp.get("check") if isinstance(inp, dict) else None)
    if check is None:
        outcome = Outcome(False, 0.0, f"no runner for check {inp!r} yet")
    else:
        try:
            outcome = check(run, inp)
        except Exception as exc:  # a broken case is a failed case, not a crashed run
            run.db.rollback()
            outcome = Outcome(False, 0.0, f"error: {type(exc).__name__}: {exc}")
    return {"id": case["id"], **outcome}


def model_name(provider: Any) -> str:
    from app.config import get_settings

    return "mock" if provider.name == "mock" else get_settings().GEMINI_MODEL


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--tag", action="append", default=[], help="run cases with this tag"
    )
    parser.add_argument("--case", action="append", default=[], help="run this case id")
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--out", type=Path, default=RESULTS)
    args = parser.parse_args(argv)

    os.environ.setdefault(
        "MODEL_LOG_PATH", str(Path(tempfile.gettempdir()) / "viva-eval-model-log.jsonl")
    )
    from app.ai.provider import get_provider
    from app.config import get_settings

    get_settings.cache_clear()
    provider = get_provider()
    cases = load_cases(args.cases)
    subset = bool(args.tag or args.case)
    if subset:
        cases = [
            c
            for c in cases
            if c["id"] in args.case or set(args.tag) & set(c.get("tags", []))
        ]
        if not cases:
            parser.error("no case matches --tag/--case")

    run = Run(provider)
    results = []
    for case in cases:
        result = run_case(run, case)
        results.append(result)
        mark = "PASS" if result["passed"] else "FAIL"
        print(f"{mark} {case['id']}: {result.get('notes', '')}", flush=True)

    model = model_name(provider)
    report = {"model": model, "provider": provider.name,
              "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
              "results": results}  # fmt: skip
    if subset and args.out.exists():
        old = json.loads(args.out.read_text(encoding="utf-8"))
        if old.get("model") == model:
            merged = {r["id"]: r for r in old.get("results", [])}
            merged.update({r["id"]: r for r in results})
            order = [c["id"] for c in load_cases(args.cases)]
            report["results"] = sorted(merged.values(),
                                       key=lambda r: order.index(r["id"]) if r["id"] in order
                                       else len(order))  # fmt: skip
        else:
            print(
                f"note: {args.out} holds results for {old.get('model')!r}; replacing it"
            )
    args.out.write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    passed = sum(r["passed"] for r in results)
    print(f"{passed}/{len(results)} passed; wrote {args.out} (model {model})")
    print(f"model requests logged to {get_settings().MODEL_LOG_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
