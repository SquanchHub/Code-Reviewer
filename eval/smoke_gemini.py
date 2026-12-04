"""Gemini smoke test (workplan A-6): at most 20 real model calls on the security fixture.

    MODEL_PROVIDER=gemini python eval/smoke_gemini.py

Refuses to run unless MODEL_PROVIDER is "gemini": it exists to spend a small, fixed number of
real calls on Vincent's project, never to run by accident on the mock or in CI. Credentials are
ADC only (``gcloud auth application-default login``); no key file.

What it does, for variety of calls within the cap, stopping wherever the budget runs out
(every call counts, retries included):
1. ingests the generated security fixture: feature naming on 2 features, then question
   generation on 2 features (no small-repo second pass) - about 4 calls,
2. one full scoring exchange on the first stored question: record_score, then the explanation
   (a retry, if the first attempt fails its checks, also counts).
It prints what came back and the calls used per stage. It writes nothing into the repo.
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

EVAL = Path(__file__).resolve().parent
for path in (EVAL.parent / "backend", EVAL):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

MAX_CALLS = 20
SMOKE_FEATURES = 2
SMOKE_ANSWER = (
    "I validate the title before storing the note, and render_note keeps the response small so "
    "the list does not send whole bodies."
)


class BudgetExceeded(RuntimeError):
    pass


class Budgeted:
    """Counts every model call and refuses the one that would pass the budget."""

    def __init__(self, inner, limit: int = MAX_CALLS) -> None:
        self.inner, self.name, self.limit, self.calls = inner, inner.name, limit, 0

    def _spend(self) -> None:
        if self.calls >= self.limit:
            raise BudgetExceeded(f"smoke budget of {self.limit} model calls is spent")
        self.calls += 1

    def complete_json(self, messages, schema):
        self._spend()
        return self.inner.complete_json(messages, schema)

    def chat_with_tools(self, messages, tools):
        self._spend()
        return self.inner.chat_with_tools(messages, tools)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gemini smoke test (<= 20 real calls)."
    )
    parser.add_argument("--max-calls", type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    if os.environ.get("MODEL_PROVIDER", "").strip().lower() != "gemini":
        print("refusing to run: set MODEL_PROVIDER=gemini (this script spends real model calls)",
              file=sys.stderr)  # fmt: skip
        return 2
    if not 1 <= args.max_calls <= MAX_CALLS:
        parser.error(f"--max-calls must be between 1 and {MAX_CALLS}")

    os.environ.setdefault(
        "MODEL_LOG_PATH",
        str(Path(tempfile.gettempdir()) / "viva-smoke-model-log.jsonl"),
    )
    from sqlalchemy import select

    import fixture_repos
    from app.ai import pipeline, questions
    from app.ai.interviewer import score_answer
    from app.ai.provider import get_provider
    from app.ai.tools import utcnow
    from app.config import get_settings
    from app.models import Answer, Feature, Question, ReviewSession
    from run_eval import Run

    get_settings.cache_clear()
    try:
        inner = get_provider()
    except (NotImplementedError, ImportError, ValueError) as exc:
        print(f"cannot start the Gemini provider: {exc}", file=sys.stderr)
        return 2
    provider = Budgeted(inner, args.max_calls)
    run = Run(provider)
    used: dict[str, int] = {}
    original = pipeline.run_model_stages
    thresholds = (questions.MIN_QUESTIONS, questions.MIN_TYPES)

    def capped(db, repo_id, **kwargs):
        # Naming on SMOKE_FEATURES features, then questions on SMOKE_FEATURES features. The
        # small-repo second pass is switched off: it would repeat a request kind already seen.
        return original(db, repo_id, provider=provider, max_features=SMOKE_FEATURES)

    fixture_repos.run_model_stages = capped
    questions.MIN_QUESTIONS, questions.MIN_TYPES = 0, 0
    try:
        repo = run.repo("security_repo")
        used["naming + questions"] = provider.calls
        features = run.db.scalars(
            select(Feature).where(Feature.repo_id == repo.id)
        ).all()
        for f in features:
            print(f"feature {f.id}: {f.name or 'pending'} | {f.summary or ''}")
        stored = run.db.scalars(
            select(Question).where(Question.repo_id == repo.id).order_by(Question.id)
        ).all()
        print(f"{len(stored)} verified questions stored")
        for q in stored[:4]:
            print(f"  [{q.type.value}] {q.text}")
        if not stored:
            print("no verified question to score; stopping")
            return 1

        # One full scoring exchange (record_score, then the explanation) on the first question.
        question = stored[0]
        session = ReviewSession(repo_id=repo.id, user_id=repo.owner_id, time_budget_min=20,
                                started_at=utcnow(), current_question_id=question.id)  # fmt: skip
        run.db.add(session)
        run.db.flush()
        answer = Answer(
            session_id=session.id, question_id=question.id, text=SMOKE_ANSWER
        )
        run.db.add(answer)
        run.db.flush()
        before = provider.calls
        print(f"scoring an answer to: {question.text}")
        try:
            score_answer(run.db, session, answer, question, provider)
        finally:
            used["scoring"] = provider.calls - before
        band = answer.band.value if answer.band else "not scored"
        print(f"scored: {band} | quote: {answer.evidence_quote!r}")
        print(f"explanation: {answer.explanation}")
    except BudgetExceeded as exc:
        print(f"stopped: {exc}")
    finally:
        fixture_repos.run_model_stages = original
        questions.MIN_QUESTIONS, questions.MIN_TYPES = thresholds
        stages = ", ".join(f"{k} {v}" for k, v in used.items())
        print(f"model calls used: {provider.calls}/{args.max_calls} ({stages})")
        print(f"requests logged to {get_settings().MODEL_LOG_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
