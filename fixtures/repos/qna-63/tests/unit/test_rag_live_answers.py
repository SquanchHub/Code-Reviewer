"""
Live answers without a database (docs/design-rag.md §6.4, §6.5, §6.7).

- The backlog: bounded, idempotent release, bound reservations.
- POST /questions through the real route: the reservation is released on every
  path that doesn't hand it off, and handed to run_attempt only for `pending`.
- run_attempt's control flow: unclaimed, timeout, internal error, finalize
  retry on lock errors, and the reservation released every time.
- The work step's outcome mapping and the citation rows it builds.

Claim, finalize, the sweeper and recovery against real MySQL locks are in
tests/integration/test_rag_attempts_db.py; the live end-to-end path is in
tests/integration/test_rag_live_e2e.py.

Run with:
    cd tests/unit && pytest test_rag_live_answers.py -v
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from app.common.dependencies import get_current_user
from app.common.exceptions import NotFoundError, register_exception_handlers
from app.config import settings
from app.database import get_db
from app.routers import qa as qa_router
from app.services import qa_service
from app.services.rag import attempts, backlog, pipeline
from app.services.rag.backlog import AiBacklog

ADMIN = SimpleNamespace(
    id="u-admin", display_name="Admin", username="admin", netid=None, role="ADMIN"
)


# --- the backlog ----------------------------------------------------------------


def test_backlog_is_bounded_and_release_is_idempotent():
    b = AiBacklog(limit=2)
    r1, r2 = b.try_reserve(), b.try_reserve()
    assert r1 and r2 and b.try_reserve() is None
    r1.release()
    r1.release()  # second release is a no-op
    assert b.held == 1
    r3 = b.try_reserve()
    assert r3 is not None and b.held == 2 and b.try_reserve() is None


def test_bound_reservation_is_released_once_by_whoever_comes_first():
    b = AiBacklog(limit=1)
    r = b.try_reserve()
    b.bind(r, 42)
    assert b.release_for(42) is True  # the sweeper
    assert b.held == 0
    r.release()  # a late run_attempt: no double decrement
    assert b.held == 0
    assert b.release_for(42) is False


def test_zero_backlog_never_reserves():
    assert AiBacklog(limit=0).try_reserve() is None


# --- POST /questions: reservation ownership (§6.4) --------------------------------


class FakeDb:
    def __init__(self, fail_commit=False):
        self.fail_commit = fail_commit
        self.commits = 0

    async def commit(self):
        if self.fail_commit:
            raise OperationalError("COMMIT", {}, Exception("db down"))
        self.commits += 1


def _question(status):
    return SimpleNamespace(
        id=77, course_id=7, title="t", body="b", status="OPEN", author=ADMIN, category_links=[],
        posts=[], closed_by=None, closed_at=None, created_at="2026-10-26T12:00:00",
        updated_at="2026-10-26T12:00:00",
        ai_attempt=SimpleNamespace(status=status, error_code=None, ingestion_profile=None,
                                   embedding_model=None, generation_model=None, threshold_used=None,
                                   top_similarity=None, truncated=False, query_truncated=False,
                                   finished_at=None),
    )  # fmt: skip


@pytest.fixture
def route(monkeypatch):
    """The real create route with the service layer and background runner stubbed."""
    state = SimpleNamespace(
        backlog=AiBacklog(limit=1),
        active_profile=True,
        create_error=None,
        db=FakeDb(),
        started=[],
        statuses=[],
    )
    monkeypatch.setattr(qa_router, "ai_backlog", state.backlog)
    monkeypatch.setattr(attempts, "ai_backlog", state.backlog)

    async def active_profile_id(db, course_id):
        return 1 if state.active_profile else None

    async def create_question(db, course_id, author, data, *, ai_attempt_status=None):
        state.statuses.append(ai_attempt_status)
        if state.create_error:
            raise state.create_error
        return _question(ai_attempt_status)

    async def run_attempt(question_id, reservation):
        state.started.append((question_id, reservation))

    monkeypatch.setattr(attempts.profiles, "active_profile_id", active_profile_id)
    monkeypatch.setattr(qa_service, "create_question", create_question)
    monkeypatch.setattr(attempts, "run_attempt", run_attempt)

    def client():
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(qa_router.router, prefix="/api")
        app.dependency_overrides[get_current_user] = lambda: ADMIN
        app.dependency_overrides[get_db] = lambda: state.db
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    state.client = client
    return state


async def _post(state):
    async with state.client() as c:
        return await c.post(
            "/api/courses/7/questions",
            json={"title": "Slip days?", "body": "How many?", "category_ids": [1]},
        )


async def test_pending_question_hands_its_reservation_to_run_attempt(route):
    r = await _post(route)
    assert r.status_code == 201, r.text
    assert r.json()["ai_pending"] is True
    assert route.statuses == ["pending"] and route.db.commits == 1
    [(qid, reservation)] = route.started
    assert qid == 77 and not reservation.released and route.backlog.held == 1
    reservation.release()  # what run_attempt's finally does
    assert route.backlog.held == 0


async def test_full_backlog_saves_the_question_as_skipped_busy(route):
    held = route.backlog.try_reserve()
    r = await _post(route)
    assert r.status_code == 201 and route.statuses == ["skipped_busy"]
    assert route.started == [] and route.backlog.held == 1
    held.release()


async def test_no_active_profile_releases_the_reservation(route):
    route.active_profile = False
    r = await _post(route)
    assert r.status_code == 201 and route.statuses == ["skipped_no_profile"]
    assert route.started == [] and route.backlog.held == 0


@pytest.mark.parametrize(
    ("setup", "status"),
    [
        (
            lambda s: setattr(
                s, "create_error", NotFoundError("Unknown category id(s)")
            ),
            404,
        ),
        (
            lambda s: setattr(
                s, "create_error", OperationalError("INSERT", {}, Exception("x"))
            ),
            500,
        ),
        (lambda s: setattr(s, "db", FakeDb(fail_commit=True)), 500),
    ],
    ids=["unknown-category", "insert-fails", "commit-fails"],
)
async def test_every_failure_before_hand_off_releases_the_reservation(
    route, setup, status
):
    setup(route)
    try:
        r = await _post(route)
        assert r.status_code == status
    except OperationalError:
        pass  # without the app's 500 handler the error propagates; the release is what matters
    assert route.started == [] and route.backlog.held == 0


async def test_cancelled_request_releases_the_reservation(route, monkeypatch):
    async def hang(db, course_id, author, data, *, ai_attempt_status=None):
        await asyncio.sleep(10)

    monkeypatch.setattr(qa_service, "create_question", hang)
    task = asyncio.create_task(_post(route))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if route.backlog.held == 1:
            break
    assert route.backlog.held == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert route.backlog.held == 0


# --- run_attempt control flow (§6.5) ----------------------------------------------


@pytest.fixture
def runner(monkeypatch):
    state = SimpleNamespace(token="tok", finalized=[], failed=[], outcome=attempts.Outcome("no_match"),
                            work_delay=0, work_error=None, finalize_errors=[])  # fmt: skip

    async def claim(qid):
        return state.token

    async def work(qid):
        await asyncio.sleep(state.work_delay)
        if state.work_error:
            raise state.work_error
        return state.outcome

    async def finalize_once(qid, token, outcome):
        if state.finalize_errors:
            raise state.finalize_errors.pop(0)
        state.finalized.append((qid, token, outcome.status, outcome.error_code))
        return outcome.status

    async def fail_if_owned(qid, token, code):
        state.failed.append((qid, token, code))
        return True

    monkeypatch.setattr(attempts, "claim", claim)
    monkeypatch.setattr(attempts, "_work", work)
    monkeypatch.setattr(attempts, "_finalize_once", finalize_once)
    monkeypatch.setattr(attempts, "_fail_if_owned", fail_if_owned)
    state.backlog = AiBacklog(limit=1)
    return state


def _lock_error(code):
    return OperationalError("SELECT ... FOR UPDATE", {}, Exception(code, "lock"))


async def test_unclaimed_attempt_does_nothing_but_release(runner):
    runner.token = None
    r = runner.backlog.try_reserve()
    await attempts.run_attempt(1, r)
    assert runner.finalized == [] and r.released


async def test_overall_timeout_is_a_failed_timeout_outcome(runner, monkeypatch):
    monkeypatch.setattr(settings, "AI_ATTEMPT_TIMEOUT_S", 0.05)
    runner.work_delay = 1
    r = runner.backlog.try_reserve()
    await attempts.run_attempt(1, r)
    assert runner.finalized == [(1, "tok", "failed", "timeout")] and r.released


async def test_unexpected_error_is_recorded_as_internal_with_the_token(runner):
    runner.work_error = RuntimeError("bug")
    r = runner.backlog.try_reserve()
    await attempts.run_attempt(1, r)
    assert runner.failed == [(1, "tok", "internal")] and r.released


async def test_finalize_retries_once_on_a_deadlock(runner):
    runner.finalize_errors = [_lock_error(1213)]
    r = runner.backlog.try_reserve()
    await attempts.run_attempt(1, r)
    assert runner.finalized == [(1, "tok", "no_match", None)] and runner.failed == []


async def test_two_lock_errors_record_db_error(runner):
    runner.finalize_errors = [_lock_error(1205), _lock_error(1213)]
    r = runner.backlog.try_reserve()
    await attempts.run_attempt(1, r)
    assert (
        runner.finalized == []
        and runner.failed == [(1, "tok", "db_error")]
        and r.released
    )


async def test_sweeper_loop_survives_a_failed_sweep():
    calls = []

    async def sweep():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("db down")
        return {}

    task = asyncio.create_task(attempts.sweeper_loop(interval_s=0.01, sweep=sweep))
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(calls) >= 2


# --- the work step and citation rows -------------------------------------------------


def _candidate(meta, text="chunk text " * 50):
    return pipeline.Candidate(id="c", resource_type=meta["resource_type"], source_url=meta["source_url"],
                              similarity_score=0.8, text=text, metadata=meta)  # fmt: skip


def test_citation_rows_for_each_target_kind():
    md = _candidate({"resource_type": "repo_markdown", "origin": "upload", "resource_id": 3, "snapshot_id": 9,
                     "source_url": "http://x/api/courses/1/rag/resources/3/files/repo/a.md",
                     "file_path": "repo/a.md", "line_start": 3, "line_end": 9})  # fmt: skip
    row = attempts.citation_row(1, md, "P2 repo")
    assert row["label"] == "P2 repo · repo/a.md · lines 3–9"
    assert (row["target_kind"], row["open_url"], row["snapshot_id"]) == (
        "app_file",
        None,
        9,
    )
    assert len(row["excerpt"]) == 300

    web = _candidate({"resource_type": "syllabus", "origin": "url", "resource_id": 1, "snapshot_id": 2,
                      "source_url": "https://example.edu/syllabus", "section_path": "Late Policy",
                      "frag_start": "Each student", "frag_end": "slip days"}, "short")  # fmt: skip
    row = attempts.citation_row(2, web, "Syllabus")
    assert row["label"] == "Syllabus · § Late Policy"
    assert row["open_url"].startswith("https://example.edu/syllabus#:~:text=")
    assert row["excerpt"] == "short"

    qa = _candidate({"resource_type": "historical_qa", "source_url": "http://x/student/questions/5",
                     "section_path": "Can slip days be used on the final?", "question_id": 5})  # fmt: skip
    row = attempts.citation_row(3, qa, None)
    assert row["label"] == "Earlier thread: Can slip days be used on the final?"
    assert (row["target_kind"], row["question_id"]) == ("thread", 5)


@pytest.fixture
def work(monkeypatch):
    state = SimpleNamespace(read=attempts._Work(7, "OPEN", "Slip days?\n\nHow many?", "sliding-window", 0.6),
                            result=None, error=None, cfgs=[])  # fmt: skip

    async def read(qid):
        return state.read

    async def answer(course_id, question, cfg, mode):
        state.cfgs.append((course_id, question, cfg, mode))
        if state.error:
            raise state.error
        return state.result

    async def names(ids):
        return {1: "Syllabus"}

    monkeypatch.setattr(attempts, "_read", read)
    monkeypatch.setattr(attempts.pipeline, "answer", answer)
    monkeypatch.setattr(attempts, "_display_names", names)
    return state


def _result(matched=True, empty=False):
    meta = {"resource_type": "syllabus", "origin": "url", "resource_id": 1, "snapshot_id": 2,
            "source_url": "https://example.edu/s", "section_path": "Late"}  # fmt: skip
    return SimpleNamespace(matched=matched, run_id=11, embedding_model="m", top_similarity=0.7,
                           query_truncated=False, generation_truncated=False, empty_output=empty,
                           answer="" if empty else "Five.", context=[_candidate(meta)] if matched else [])  # fmt: skip


async def test_work_uses_the_active_profile_threshold_and_live_mode(work):
    work.result = _result()
    outcome = await attempts._work(1)
    [(course_id, question, cfg, mode)] = work.cfgs
    assert (course_id, question, mode) == (
        7,
        "Slip days?\n\nHow many?",
        pipeline.Mode.LIVE,
    )
    assert (cfg.ingestion_profile, cfg.similarity_threshold) == ("sliding-window", 0.6)
    assert cfg.system_prompt == settings.RAG_DEFAULT_SYSTEM_PROMPT
    assert outcome.status == "answered" and outcome.answer == "Five."
    assert outcome.citations[0]["label"] == "Syllabus · § Late"
    assert outcome.meta["ingestion_run_id"] == 11 and outcome.meta["system_prompt"]


@pytest.mark.parametrize(
    ("read_status", "profile", "expected"),
    [
        ("CLOSED", "sliding-window", "skipped_closed"),
        ("OPEN", None, "skipped_no_profile"),
    ],
)
async def test_work_skips_closed_threads_and_missing_profiles(
    work, read_status, profile, expected
):
    work.read = attempts._Work(7, read_status, "q", profile, 0.6 if profile else None)
    outcome = await attempts._work(1)
    assert outcome.status == expected and work.cfgs == []


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (pipeline.GenerationBusy("x"), "busy"),
        (pipeline.GenerationError("x"), "ollama_error"),
        (pipeline.ModelUnavailable("x"), "model_unavailable"),
        (pipeline.EmbedError("x"), "embed_error"),
        (pipeline.RetrievalError("x"), "chroma_error"),
        (pipeline.CollectionGone("x"), "collection_gone"),
        (pipeline.PromptTooLong("fixed_parts"), "prompt_too_long"),
        (pipeline.ProfileNotReady("x"), "internal"),
    ],
)
async def test_pipeline_errors_map_to_attempt_codes(work, error, code):
    work.error = error
    outcome = await attempts._work(1)
    assert (outcome.status, outcome.error_code) == ("failed", code)
    assert outcome.meta["ingestion_profile"] == "sliding-window"


async def test_unmatched_and_empty_answers(work):
    work.result = _result(matched=False)
    assert (await attempts._work(1)).status == "no_match"
    work.result = _result(empty=True)
    outcome = await attempts._work(1)
    assert (outcome.status, outcome.error_code) == ("failed", "empty_output")


def test_the_module_backlog_is_the_route_backlog():
    assert qa_router.ai_backlog is backlog.ai_backlog is attempts.ai_backlog
