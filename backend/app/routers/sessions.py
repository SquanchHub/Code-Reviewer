"""Mock review sessions and score disputes (spec: API; workplan §4.4, A-4).

    POST /repos/{id}/sessions        start a session (time budget, optional feature focus)
    GET  /sessions/{sid}             state, current question, elapsed time (never an explanation)
    POST /sessions/{sid}/next        the current question, or the agent's next one
    POST /sessions/{sid}/answers     submit, score and unlock the explanation
    POST /sessions/{sid}/end         end the session and recompute mastery
    POST /answers/{aid}/flag         dispute a score

Session states (``review_sessions.status`` plus the resume pointers ``current_question_id`` and
``current_parent_answer_id``):

* active, nothing pending: ``/next`` asks the agent and makes its question current.
* active, a question pending: ``/next`` returns it again (double clicks, reloads). ``/answers``
  accepts only that question. Its text is saved first, then scored; a follow-up becomes the
  current question, otherwise nothing is pending.
* past the time budget: ``/next`` returns 409 ``time_up``; a pending question can still be
  answered.
* ended: ``/next`` and ``/answers`` return 409 ``session_ended``; ``/end`` again is a no-op.

A model outage returns 503 ``model_unavailable`` with the session still active. A submitted
answer whose scoring was interrupted keeps its text, and submitting again re-scores it.

Ownership comes from Vincent's ``app.auth.deps`` (V-2) and mastery from ``app.mastery`` (V-4),
called with their workplan §4.2 signatures. Errors are ``{"detail", "code"}``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any, NoReturn

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.interviewer import ask_question, score_answer
from app.ai.provider import ModelProvider, ModelUnavailable, get_provider
from app.ai.tools import utcnow
from app.auth.deps import current_user, get_owned_answer, get_owned_repo, get_owned_session
from app.db import get_db
from app.mastery import refresh_mastery
from app.models import (
    Answer,
    Feature,
    FlagStatus,
    Question,
    Repo,
    RepoFile,
    RepoStatus,
    ReviewSession,
    ScoreFlag,
    SessionStatus,
    User,
)

log = logging.getLogger(__name__)

MAX_BUDGET_MIN = 240
MAX_ANSWER_CHARS = 5000
MAX_REASON_CHARS = 1000
UNAVAILABLE = "Reviewer is unavailable; your progress is saved."


class ApiError(Exception):
    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


class _Route(APIRoute):
    """Turns ApiError into the shared ``{"detail", "code"}`` error body for this router's
    routes, without needing an app-wide exception handler."""

    def get_route_handler(self) -> Callable:
        handler = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            try:
                return await handler(request)
            except ApiError as exc:
                body = {"detail": exc.detail, "code": exc.code}
                return JSONResponse(status_code=exc.status, content=body)

        return wrapped


router = APIRouter(route_class=_Route, tags=["sessions"])


def model_provider() -> ModelProvider:
    """FastAPI dependency (tests override it)."""
    return get_provider()


# --- request bodies --------------------------------------------------------------------------


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionCreate(_Body):
    time_budget_min: int = Field(ge=1, le=MAX_BUDGET_MIN)
    feature_id: int | None = Field(default=None, ge=1)


class AnswerSubmit(_Body):
    question_id: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=MAX_ANSWER_CHARS)
    parent_answer_id: int | None = Field(default=None, ge=1)


class FlagCreate(_Body):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=MAX_REASON_CHARS)


# --- shapes (workplan §4.4) ------------------------------------------------------------------


def _question_json(db: Session, q: Question) -> dict[str, Any]:
    path = db.scalar(select(RepoFile.path).where(RepoFile.id == q.cite_file_id))
    return {
        "id": q.id,
        "type": q.type.value,
        "text": q.text,
        "feature_id": q.feature_id,
        "cite": {"file_id": q.cite_file_id, "path": path, "start": q.cite_start, "end": q.cite_end},
    }


def _elapsed_s(session: ReviewSession, now: datetime | None = None) -> int:
    end = session.ended_at or now or utcnow()
    return max(0, int((end - session.started_at).total_seconds()))


def _session_json(db: Session, session: ReviewSession) -> dict[str, Any]:
    answered = db.scalar(
        select(func.count(Answer.id)).where(
            Answer.session_id == session.id, Answer.explanation.is_not(None)
        )
    )
    current = None
    if session.current_question_id is not None:
        q = db.get(Question, session.current_question_id)
        if q is not None:
            current = {
                "question": _question_json(db, q),
                "parent_answer_id": session.current_parent_answer_id,
            }
    return {
        "id": session.id,
        "repo_id": session.repo_id,
        "status": session.status.value,
        "time_budget_min": session.time_budget_min,
        "started_at": session.started_at.isoformat(),
        "elapsed_s": _elapsed_s(session),
        "answered": answered,
        "current": current,
    }


def _require_active(session: ReviewSession) -> None:
    if session.status != SessionStatus.active:
        raise ApiError(409, "session_ended", "This review session has ended.")


def _unavailable(db: Session, exc: ModelUnavailable, *, keep: bool) -> NoReturn:
    """503 model_unavailable. ``keep`` commits what was saved before the model call (a
    submitted answer's text); otherwise nothing from this request is kept."""
    if keep:
        db.commit()
    else:
        db.rollback()
    log.warning("model unavailable: %s", exc)
    raise ApiError(503, "model_unavailable", UNAVAILABLE)


# --- endpoints -------------------------------------------------------------------------------


@router.post("/repos/{repo_id}/sessions", status_code=201)
def create_session(
    body: SessionCreate,
    repo: Repo = Depends(get_owned_repo),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if repo.status != RepoStatus.ready:
        raise ApiError(409, "repo_not_ready", "This repository is still being processed.")
    if body.feature_id is not None:
        feature = db.get(Feature, body.feature_id)
        if feature is None or feature.repo_id != repo.id:
            raise ApiError(404, "feature_not_found", "No such feature in this repository.")
    session = ReviewSession(
        repo_id=repo.id,
        user_id=user.id,
        started_at=utcnow(),
        time_budget_min=body.time_budget_min,
        status=SessionStatus.active,
        feature_id=body.feature_id,
    )
    db.add(session)
    db.commit()
    return _session_json(db, session)


@router.get("/sessions/{sid}")
def get_session(
    session: ReviewSession = Depends(get_owned_session), db: Session = Depends(get_db)
) -> dict[str, Any]:
    return _session_json(db, session)


@router.post("/sessions/{sid}/next")
def next_question(
    session: ReviewSession = Depends(get_owned_session),
    db: Session = Depends(get_db),
    provider: ModelProvider = Depends(model_provider),
) -> dict[str, Any]:
    _require_active(session)
    if session.current_question_id is not None:
        question = db.get(Question, session.current_question_id)
    else:
        if _elapsed_s(session) >= session.time_budget_min * 60:
            raise ApiError(409, "time_up", "The time budget for this session is used up.")
        try:
            question = ask_question(db, session, provider)
        except ModelUnavailable as exc:
            _unavailable(db, exc, keep=False)
        if question is None:
            raise ApiError(409, "no_questions_left", "There are no more questions to ask here.")
        session.current_question_id = question.id
        session.current_parent_answer_id = None
        db.commit()
    assert question is not None
    return {
        "question": _question_json(db, question),
        "is_follow_up": session.current_parent_answer_id is not None,
        "parent_answer_id": session.current_parent_answer_id,
    }


@router.post("/sessions/{sid}/answers")
def submit_answer(
    body: AnswerSubmit,
    session: ReviewSession = Depends(get_owned_session),
    db: Session = Depends(get_db),
    provider: ModelProvider = Depends(model_provider),
) -> dict[str, Any]:
    _require_active(session)
    parent_id = session.current_parent_answer_id
    if body.question_id != session.current_question_id or (
        body.parent_answer_id is not None and body.parent_answer_id != parent_id
    ):
        raise ApiError(409, "not_current_question", "Answer the question currently shown.")
    question = db.get(Question, body.question_id)
    if question is None:
        raise ApiError(409, "not_current_question", "Answer the question currently shown.")

    # A submission whose scoring was cut short by an outage is re-used, not duplicated.
    answer = db.scalar(
        select(Answer).where(
            Answer.session_id == session.id,
            Answer.question_id == question.id,
            Answer.explanation.is_(None),
        )
    )
    if answer is None:
        answer = Answer(session_id=session.id, question_id=question.id, parent_answer_id=parent_id,
                        text=body.text)  # fmt: skip
        db.add(answer)
    else:
        answer.text = body.text
    db.flush()

    try:
        follow_up = score_answer(db, session, answer, question, provider)
    except ModelUnavailable as exc:
        _unavailable(db, exc, keep=True)

    if follow_up is not None:
        session.current_question_id = follow_up.id
        session.current_parent_answer_id = answer.id
    else:
        session.current_question_id = None
        session.current_parent_answer_id = None
    db.commit()
    if answer.band is not None:
        # F2: keep the mastery cache in step with the graph's live node colours, so a session
        # the student never ends still counts. /end recomputes again (cheap, idempotent).
        # After the commit, so a clash on the cache can't take the score with it.
        refresh_mastery(db, session.user_id, session.repo_id)
    return {
        "answer_id": answer.id,
        "band": answer.band.value if answer.band else None,
        "evidence_quote": answer.evidence_quote,
        "evidence_cite": answer.evidence_cite,
        "explanation": answer.explanation,
    }


@router.post("/sessions/{sid}/end")
def end_session(
    session: ReviewSession = Depends(get_owned_session), db: Session = Depends(get_db)
) -> dict[str, Any]:
    if session.status == SessionStatus.active:
        session.status = SessionStatus.ended
        session.ended_at = utcnow()
        session.current_question_id = None
        session.current_parent_answer_id = None
        db.commit()
        refresh_mastery(db, session.user_id, session.repo_id)
    return {"repo_id": session.repo_id, "status": session.status.value}


@router.post("/answers/{aid}/flag", status_code=201)
def flag_answer(
    body: FlagCreate,
    answer: Answer = Depends(get_owned_answer),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if answer.explanation is None:
        raise ApiError(409, "not_scored_yet", "This answer hasn't been through scoring yet.")
    open_flag = db.scalar(
        select(ScoreFlag.id).where(
            ScoreFlag.answer_id == answer.id, ScoreFlag.status == FlagStatus.open
        )
    )
    if open_flag is not None:
        raise ApiError(409, "flag_exists", "This score is already disputed.")
    flag = ScoreFlag(answer_id=answer.id, reason=body.reason, status=FlagStatus.open)
    db.add(flag)
    db.commit()
    return {"flag_id": flag.id, "status": flag.status.value}
