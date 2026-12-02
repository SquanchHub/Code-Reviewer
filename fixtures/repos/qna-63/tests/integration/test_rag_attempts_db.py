"""
Live-answer attempts against real MySQL locks (docs/design-rag.md §6.5–§6.7).

Runs on a disposable MySQL (disposable.py), never the dev database. A script
runs inside the backend image with the real `attempts` module; only the RAG
pipeline (or the whole work step) is replaced with deterministic fakes, so the
claim, finalize, sweeper and recovery SQL run for real.

Run with:
    cd tests/integration && pytest test_rag_attempts_db.py -v
"""

from __future__ import annotations

import json

import pytest

from .disposable import DisposableDb

_SEED = """
INSERT INTO users (id, netid, display_name, role) VALUES ('u-stud', 'stud1', 'Student', 'USER');
INSERT INTO courses (id, name, semester) VALUES (1, 'CS 639', 'Fall');
INSERT INTO rag_ingestion_profiles (id, course_id, name, embedding_model, query_instruction,
  document_prefix, chunking, default_threshold)
  VALUES (1, 1, 'sliding-window', 'sentence-transformers/all-MiniLM-L6-v2', '', '', '{}', 0.55);
INSERT INTO rag_course_settings (course_id, active_profile_id) VALUES (1, 1);
"""

_SCRIPT = r'''
import asyncio, json, logging
logging.disable(logging.CRITICAL)
from sqlalchemy import text
from app.config import settings
from app.database import AsyncSessionLocal, engine
from app.services.rag import attempts, pipeline
from app.services.rag.backlog import ai_backlog
engine.echo = False
out = {}

async def sql(stmt, **params):
    async with AsyncSessionLocal() as db:
        res = await db.execute(text(stmt), params)
        await db.commit()
        return res

async def rows(stmt, **params):
    async with AsyncSessionLocal() as db:
        return [list(r) for r in (await db.execute(text(stmt), params)).all()]

async def new_question(qid, status="OPEN", attempt="pending", extra=""):
    await sql(f"INSERT INTO questions (id, course_id, author_user_id, title, body, status) "
              f"VALUES ({qid}, 1, 'u-stud', 'Slip days {qid}?', 'How many?', '{status}')")
    if attempt:
        await sql(f"INSERT INTO ai_answer_attempts (question_id, status{', ' if extra else ''}{extra.split('=')[0] if extra else ''}) "
                  f"VALUES ({qid}, '{attempt}'{', ' + extra.split('=')[1] if extra else ''})")

async def state(qid):
    [a] = await rows("SELECT status, error_code, post_id IS NOT NULL, finished_at IS NOT NULL, "
                     "threshold_used, ingestion_profile FROM ai_answer_attempts WHERE question_id = :q", q=qid)
    posts = await rows("SELECT id, author_user_id, author_role FROM posts WHERE question_id = :q", q=qid)
    cites = await rows("SELECT c.`rank`, c.label FROM ai_answer_citations c JOIN posts p ON p.id = c.post_id "
                       "WHERE p.question_id = :q ORDER BY c.`rank`", q=qid)
    q = await rows("SELECT status FROM questions WHERE id = :q", q=qid)
    return {"attempt": a, "posts": posts, "citations": cites, "question": q[0][0] if q else None}

CITES = [
    {"rank": 1, "resource_type": "syllabus", "target_kind": "external", "source_url": "https://e/s",
     "open_url": "https://e/s#:~:text=five", "label": "Syllabus · § Late", "excerpt": "Five slip days."},
    {"rank": 2, "resource_type": "historical_qa", "target_kind": "thread", "source_url": "http://x/q/1",
     "open_url": None, "label": "Earlier thread: Late?", "excerpt": "Q: Late?", "question_id": 1},
]
def answered(answer="Five slip days."):
    return attempts.Outcome("answered", answer=answer, citations=[dict(c) for c in CITES],
                            meta={"ingestion_profile": "sliding-window", "threshold_used": 0.55})

def fake_work(outcome_factory, delay=0.0, before=None):
    async def work(qid):
        if before: await before(qid)
        await asyncio.sleep(delay)
        return outcome_factory()
    return work

real_work = attempts._work

async def main():
    # session lock-wait bound (§6.6)
    async with AsyncSessionLocal() as db:
        await attempts._ai_session_setup(db)
        out["lock_wait"] = (await db.execute(text("SELECT @@session.innodb_lock_wait_timeout"))).scalar()

    # 1. two concurrent claims → one token
    await new_question(1)
    tokens = await asyncio.gather(attempts.claim(1), attempts.claim(1))
    out["claims"] = sorted(t is not None for t in tokens)

    # 2. matched → post + citations + answered, in one finalize
    await new_question(2)
    attempts._work = fake_work(answered)
    r = ai_backlog.try_reserve(); ai_backlog.bind(r, 2)
    await attempts.run_attempt(2, r)
    out["matched"] = await state(2); out["matched_released"] = r.released

    # 3. duplicate execution: two runners for one question → one post
    await new_question(3)
    attempts._work = fake_work(answered, delay=0.2)
    r1, r2 = ai_backlog.try_reserve(), ai_backlog.try_reserve()
    await asyncio.gather(attempts.run_attempt(3, r1), attempts.run_attempt(3, r2))
    out["duplicate"] = await state(3); out["duplicate_released"] = [r1.released, r2.released]

    # 4. a stolen/swept attempt: finalize with the wrong token writes nothing
    await new_question(4)
    tok = await attempts.claim(4)
    out["stolen"] = await attempts.finalize(4, "not-" + tok, answered())
    out["stolen_state"] = await state(4)

    # 5. the unique AI slot holds even if an attempt is forced to run again
    await sql("UPDATE ai_answer_attempts SET status = 'pending', post_id = NULL WHERE question_id = 2")
    attempts._work = fake_work(answered)
    r = ai_backlog.try_reserve()
    await attempts.run_attempt(2, r)
    out["second_ai_post"] = await state(2)

    # 6. closed during work → discarded at finalize
    await new_question(6)
    async def close(qid): await sql("UPDATE questions SET status = 'CLOSED' WHERE id = :q", q=qid)
    attempts._work = fake_work(answered, before=close)
    await attempts.run_attempt(6, ai_backlog.try_reserve())
    out["closed_during_work"] = await state(6)

    # 7. closed and reopened during work → posted
    await new_question(7)
    async def close_reopen(qid):
        await close(qid); await sql("UPDATE questions SET status = 'OPEN' WHERE id = :q", q=qid)
    attempts._work = fake_work(answered, before=close_reopen)
    await attempts.run_attempt(7, ai_backlog.try_reserve())
    out["reopened"] = await state(7)

    # 8. finalize waits for a concurrent close holding the question lock, then sees CLOSED
    await new_question(8)
    tok = await attempts.claim(8)
    async def closer():
        async with AsyncSessionLocal() as db:
            await db.execute(text("SELECT id FROM questions WHERE id = 8 FOR UPDATE"))
            await db.execute(text("UPDATE questions SET status = 'CLOSED' WHERE id = 8"))
            await asyncio.sleep(1.0)
            await db.commit()
    task = asyncio.create_task(closer()); await asyncio.sleep(0.2)
    out["finalize_after_close"] = await attempts.finalize(8, tok, answered())
    await task
    out["finalize_after_close_state"] = await state(8)

    # 9. real work step: CLOSED before work, unmatched, service failure, active threshold
    attempts._work = real_work
    calls = []
    async def answer(course_id, question, cfg, mode):
        calls.append([course_id, cfg.ingestion_profile, cfg.similarity_threshold, mode.value])
        if "fail" in question: raise pipeline.GenerationError("ConnectError")
        return type("R", (), dict(matched=False, run_id=5, embedding_model="m", top_similarity=0.3,
                                   query_truncated=False, generation_truncated=False))()
    pipeline.answer = answer
    await new_question(9, status="CLOSED")
    await attempts.run_attempt(9, ai_backlog.try_reserve())
    out["closed_before_work"] = await state(9)
    await new_question(10)
    await attempts.run_attempt(10, ai_backlog.try_reserve())
    out["unmatched"] = await state(10)
    await sql("INSERT INTO questions (id, course_id, author_user_id, title, body) VALUES (11, 1, 'u-stud', 'fail please', 'x')")
    await sql("INSERT INTO ai_answer_attempts (question_id, status) VALUES (11, 'pending')")
    await attempts.run_attempt(11, ai_backlog.try_reserve())
    out["service_failure"] = await state(11)
    out["pipeline_calls"] = calls

    # 10. lock waits: two timeouts → db_error once the lock is free (AI_LOCK_WAIT_S = 1)
    settings.AI_LOCK_WAIT_S = 1
    await new_question(12)
    tok = await attempts.claim(12)
    async def holder():
        async with AsyncSessionLocal() as db:
            await db.execute(text("SELECT id FROM questions WHERE id = 12 FOR UPDATE"))
            await asyncio.sleep(2.6)
            await db.commit()
    task = asyncio.create_task(holder()); await asyncio.sleep(0.2)
    out["lock_timeouts"] = await attempts.finalize(12, tok, answered())
    await task
    out["lock_timeouts_state"] = await state(12)
    settings.AI_LOCK_WAIT_S = 10

    # 11. sweeper: expired lease, stale pending, fresh pending untouched; reservations released
    await new_question(13, attempt="running", extra="lease_expires_at=NOW() - INTERVAL 5 SECOND")
    await new_question(14, attempt="pending", extra="created_at=NOW() - INTERVAL 3600 SECOND")
    await new_question(15)
    r13, r14 = ai_backlog.try_reserve(), ai_backlog.try_reserve()
    ai_backlog.bind(r13, 13); ai_backlog.bind(r14, 14)
    held_before = ai_backlog.held
    out["sweep1"] = await attempts.sweep_once()
    out["sweep2"] = await attempts.sweep_once()
    out["sweep_states"] = [(await state(q))["attempt"][:2] for q in (13, 14, 15)]
    out["sweep_released"] = [r13.released, r14.released, held_before - ai_backlog.held]

    # 12. startup recovery: pending/running → abandoned, terminal rows untouched
    await new_question(16, attempt="running")
    out["recovered"] = await attempts.recover_at_startup()
    out["recovery_states"] = [(await state(q))["attempt"][:2] for q in (1, 4, 15, 16, 2)]
    out["questions_kept"] = (await rows("SELECT COUNT(*) FROM questions"))[0][0]
    out["backlog_held_at_end"] = ai_backlog.held
    print("RESULT " + json.dumps(out, default=str))

asyncio.run(main())
'''


@pytest.fixture(scope="module")
def result():
    db = DisposableDb()
    db.start()
    try:
        up = db.alembic("upgrade", "head")
        assert up.returncode == 0, up.stderr
        db.sql(_SEED)
        run = db.python(_SCRIPT)
        line = next((ln for ln in run.stdout.splitlines() if ln.startswith("RESULT ")), None)
        assert line, run.stderr[-4000:]
        yield json.loads(line[7:])
    finally:
        db.stop()


def test_ai_sessions_bound_lock_waits(result):
    assert result["lock_wait"] == 10


def test_concurrent_claims_give_one_token(result):
    assert result["claims"] == [False, True]


def test_matched_attempt_posts_answer_citations_and_status_together(result):
    s = result["matched"]
    assert s["attempt"][:4] == ["answered", None, 1, 1]
    assert s["attempt"][4] == pytest.approx(0.55) and s["attempt"][5] == "sliding-window"
    [[_, author, role]] = s["posts"]
    assert (author, role) == (None, "AI")
    assert s["citations"] == [[1, "Syllabus · § Late"], [2, "Earlier thread: Late?"]]
    assert result["matched_released"] is True


def test_duplicate_execution_posts_once(result):
    s = result["duplicate"]
    assert len(s["posts"]) == 1 and s["attempt"][0] == "answered"
    assert result["duplicate_released"] == [True, True]


def test_wrong_claim_token_is_discarded(result):
    assert result["stolen"] == "discarded"
    assert result["stolen_state"]["attempt"][0] == "running" and result["stolen_state"]["posts"] == []


def test_the_database_refuses_a_second_ai_post(result):
    s = result["second_ai_post"]
    assert len(s["posts"]) == 1  # the unique AI slot held
    assert s["attempt"][:2] == ["failed", "internal"]


def test_thread_closed_during_work_discards_the_answer(result):
    s = result["closed_during_work"]
    assert s["attempt"][:3] == ["skipped_closed", None, 0] and s["posts"] == []
    assert s["question"] == "CLOSED"


def test_thread_reopened_during_work_gets_the_answer(result):
    assert result["reopened"]["attempt"][0] == "answered" and len(result["reopened"]["posts"]) == 1


def test_finalize_waits_for_a_concurrent_close_and_sees_it(result):
    assert result["finalize_after_close"] == "skipped_closed"
    assert result["finalize_after_close_state"]["posts"] == []


def test_real_work_step_outcomes(result):
    assert result["closed_before_work"]["attempt"][:2] == ["skipped_closed", None]
    assert result["unmatched"]["attempt"][:3] == ["no_match", None, 0]
    failure = result["service_failure"]
    assert failure["attempt"][:2] == ["failed", "ollama_error"]
    assert failure["question"] == "OPEN"  # the saved question survives
    # Only the two OPEN questions reached the pipeline, live mode, active profile threshold.
    assert result["pipeline_calls"] == [[1, "sliding-window", 0.55, "live"]] * 2


def test_two_lock_timeouts_record_db_error(result):
    assert result["lock_timeouts"] == "failed"
    assert result["lock_timeouts_state"]["attempt"][:2] == ["failed", "db_error"]
    assert result["lock_timeouts_state"]["posts"] == []


def test_sweeper_fails_overruns_and_releases_reservations(result):
    assert result["sweep1"] == {"lease_expired": 1, "stale_pending": 1}
    assert result["sweep2"] == {"lease_expired": 0, "stale_pending": 0}
    assert result["sweep_states"] == [
        ["failed", "lease_expired"],
        ["failed", "stale_pending"],
        ["pending", None],
    ]
    assert result["sweep_released"] == [True, True, 2]


def test_startup_recovery_abandons_unfinished_attempts_only(result):
    # q1 and q4 were left running (the losing claim and the stolen token),
    # q15 pending and q16 running: all four belonged to "the previous process".
    assert result["recovered"] == 4
    assert result["recovery_states"] == [
        ["failed", "abandoned"],
        ["failed", "abandoned"],
        ["failed", "abandoned"],
        ["failed", "abandoned"],
        ["failed", "internal"],  # already terminal: untouched
    ]
    assert result["questions_kept"] == 15  # every question created (ids 1-16 except 5) is still there
    assert result["backlog_held_at_end"] == 0
