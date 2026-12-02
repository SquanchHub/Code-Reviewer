"""
Unit tests for historical Q&A pairs (docs/design-rag.md §8.4; §16:
historical-pair eligibility including AI and student-only cases, pairs stay
atomic, key windows share a pair_id).

Run with:
    cd tests/unit && pytest test_rag_historical_qa.py -v
"""

from __future__ import annotations

from app.services.rag.historical_qa import (
    PostRow,
    ThreadRow,
    build_pairs,
    pair_text,
    qa_source_ref,
)
from app.services.rag.tokenization import count_content_tokens, count_generator_tokens


def _post(role, body, kind="ANSWER", accepted=False):
    return PostRow(author_role=role, kind=kind, body=body, is_accepted=accepted)


def _thread(
    qid, posts, status="CLOSED", title=None, body="How many slip days do we get?"
):
    return ThreadRow(qid, title or f"Question {qid}", body, status, tuple(posts))


def _build(threads, **kw):
    kw.setdefault("window_size", 254)
    kw.setdefault("window_overlap", 32)
    kw.setdefault("max_pair_tokens", 1500)
    return build_pairs(threads, **kw)


# ---------------------------------------------------------------------------
# Eligibility and the answer side
# ---------------------------------------------------------------------------


def test_accepted_human_answer_is_the_answer_even_from_a_student():
    t = _thread(
        1,
        [
            _post("STAFF", "staff reply"),
            _post("STUDENT", "five slip days", accepted=True),
        ],
        status="OPEN",
    )
    pairs, skipped = _build([t])
    [p] = pairs
    assert p.text == pair_text(t.title, t.body, ["five slip days"])
    assert skipped == {}


def test_without_an_accepted_answer_all_staff_answers_are_joined_in_order():
    t = _thread(
        2,
        [
            _post("STAFF", "first"),
            _post("STUDENT", "student guess"),
            _post("STAFF", "follow-up note", kind="FOLLOWUP"),
            _post("STAFF", "second"),
        ],
    )
    [p], _ = _build([t])
    assert p.text == pair_text(t.title, t.body, ["first", "second"])


def test_closed_thread_with_only_student_answers_is_not_verified():
    t = _thread(3, [_post("STUDENT", "maybe 3?"), _post("STUDENT", "I think 5")])
    pairs, skipped = _build([t])
    assert pairs == [] and skipped == {"skipped_no_verified_answer": 1}


def test_open_thread_without_an_accepted_answer_is_not_eligible_or_counted():
    t = _thread(4, [_post("STAFF", "an answer")], status="OPEN")
    assert _build([t]) == ([], {})


def test_ai_posts_are_never_used():
    accepted_ai = _thread(
        5,
        [
            _post("AI", "ai answer", accepted=True),
            _post("STAFF", "staff answer"),
        ],
        status="OPEN",
    )
    only_ai = _thread(6, [_post("AI", "ai answer")])
    pairs, skipped = _build([accepted_ai, only_ai])
    # An accepted AI answer still makes the thread eligible; its answer side
    # falls back to the human staff answers.
    assert [p.question_id for p in pairs] == [5]
    assert pairs[0].text == pair_text("Question 5", accepted_ai.body, ["staff answer"])
    assert "ai answer" not in pairs[0].text
    assert skipped == {"skipped_no_verified_answer": 1}


def test_followups_are_never_used_even_from_staff():
    t = _thread(7, [_post("STAFF", "a followup", kind="FOLLOWUP")])
    assert _build([t]) == ([], {"skipped_no_verified_answer": 1})


def test_pair_text_format():
    assert pair_text("Late days?", "How many?", ["Five.", "Not on finals."]) == (
        "Q: Late days?\n\nHow many?\n\nA: Five.\n\nNot on finals."
    )


# ---------------------------------------------------------------------------
# Size and atomicity
# ---------------------------------------------------------------------------


def test_oversized_pairs_are_skipped_with_the_generator_tokenizer():
    long_answer = "slip days " * 400
    t = _thread(8, [_post("STAFF", long_answer)])
    tokens = count_generator_tokens(pair_text(t.title, t.body, [long_answer]))
    assert _build([t], max_pair_tokens=tokens)[0]  # exactly at the limit: kept
    assert _build([t], max_pair_tokens=tokens - 1) == ([], {"skipped_oversized": 1})


def test_short_key_is_one_window():
    [p], _ = _build([_thread(9, [_post("STAFF", "five")])])
    assert p.key_windows == (f"{p.title}\n\n{p.body}",)
    assert p.pair_id == "qa-9"


def test_long_key_gets_overlapping_windows_and_the_pair_stays_whole():
    body = " ".join(f"detail{i} about the late policy" for i in range(120))
    t = _thread(10, [_post("STAFF", "Five days.")], body=body)
    [p], _ = _build([t], window_size=64, window_overlap=8)
    key = f"{t.title}\n\n{body}"
    assert len(p.key_windows) > 1
    assert all(count_content_tokens(w) <= 64 for w in p.key_windows)
    assert all(w in key for w in p.key_windows)
    assert p.key_windows[0].startswith(t.title) and key.endswith(p.key_windows[-1])
    assert p.text == pair_text(t.title, body, ["Five days."])  # never split


def test_pairs_are_ordered_by_question_id():
    threads = [_thread(i, [_post("STAFF", "x")]) for i in (30, 10, 20)]
    assert [p.question_id for p in _build(threads)[0]] == [10, 20, 30]


# ---------------------------------------------------------------------------
# source_ref (§8.4)
# ---------------------------------------------------------------------------


def test_source_ref_counts_pairs_and_hashes_their_texts():
    threads = [_thread(i, [_post("STAFF", f"a{i}")]) for i in (1, 2)]
    pairs, _ = _build(threads)
    ref = qa_source_ref(pairs)
    count, digest = ref.split(":")
    assert count == "2" and len(digest) == 64
    assert qa_source_ref(list(reversed(pairs))) == ref
    changed, _ = _build([threads[0], _thread(2, [_post("STAFF", "edited")])])
    assert qa_source_ref(changed) != ref
    assert (
        qa_source_ref([])
        == "0:" + "<PLACEHOLDER>"
    )
