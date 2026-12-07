"""V-5: ``app.review_path`` (F13) and ``GET /api/repos/{id}/report``."""

from __future__ import annotations

import pytest
from test_mastery import World

from app import models as m
from app.models import Band
from app.review_path import candidates, review_path


@pytest.fixture
def w(db) -> World:
    return World(db)


def ids(items) -> list[int]:
    return [item.symbol_id for item in items]


# --- review_path (F13) ------------------------------------------------------------------------


def test_unasked_repo_is_listed_in_call_order(w):
    a, b, c = w.symbol(), w.symbol(), w.symbol()
    w.feature(a, b, c)  # depths 0, 1, 2
    items = candidates(w.db, w.alice.id, w.repo.id)
    assert ids(items) == [a.id, b.id, c.id]
    assert {i.band for i in items} == {Band.not_yet}
    assert {i.est_min for i in items} == {6}
    assert all(i.missed == [] for i in items)


def test_weakest_first_and_strong_left_out(w):
    a, b, c, d = w.symbol(), w.symbol(), w.symbol(), w.symbol()
    f = w.feature(a, b, c, d)
    w.answer(a, Band.partial, f)
    w.answer(b, Band.strong, f)
    w.answer(d, Band.weak, f)
    items = candidates(w.db, w.alice.id, w.repo.id)
    # weak (d), then not_yet (c), then partial (a); strong (b) is not listed.
    assert ids(items) == [d.id, c.id, a.id]
    assert [i.est_min for i in items] == [8, 6, 4]


def test_tie_broken_by_smallest_depth_over_features(w):
    a, b, shared = w.symbol(), w.symbol(), w.symbol()
    w.feature(a, b, shared)  # shared at depth 2 here
    w.feature(shared)  # ... and the entry (depth 0) of another feature
    items = candidates(w.db, w.alice.id, w.repo.id)
    assert ids(items) == [a.id, shared.id, b.id]  # a and shared both depth 0; a first by line/id
    assert len(items) == 3  # a shared symbol is listed once


def test_latest_answer_decides_the_band(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.weak, f)
    w.answer(a, Band.strong, f)
    assert candidates(w.db, w.alice.id, w.repo.id) == []


def test_unscored_answers_do_not_count(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.weak, f)
    w.answer(a, None, f)  # "not scored" (F6) leaves the weak band in place
    [item] = candidates(w.db, w.alice.id, w.repo.id)
    assert item.band == Band.weak


def test_cut_at_the_budget_keeps_order(w):
    a, b, c = w.symbol(), w.symbol(), w.symbol()
    f = w.feature(a, b, c)
    w.answer(a, Band.weak, f)  # 8
    w.answer(b, Band.weak, f)  # 8
    w.answer(c, Band.partial, f)  # 4
    assert ids(review_path(w.db, w.alice.id, w.repo.id, 20)) == [a.id, b.id, c.id]
    # 19: a + b = 16, then c (4) would make 20 > 19, so the path stops there.
    assert ids(review_path(w.db, w.alice.id, w.repo.id, 19)) == [a.id, b.id]
    # The cut never lets a later, shorter item jump ahead of one that doesn't fit.
    assert ids(review_path(w.db, w.alice.id, w.repo.id, 12)) == [a.id]
    assert review_path(w.db, w.alice.id, w.repo.id, 7) == []


def test_missed_lists_questions_last_answered_weakly(w):
    a = w.symbol()
    f = w.feature(a)

    def ask(band, text):
        answer = w.answer(a, band, f)
        w.db.get(m.Question, answer.question_id).text = text
        return answer

    ask(Band.weak, "Why a list here?")
    ask(Band.partial, "What if the input is empty?")
    redone = ask(Band.weak, "Why no cache?")
    # A later strong answer on the same question: no longer missed.
    w.db.add(m.Answer(session_id=w.default_session.id, question_id=redone.question_id, text="t",
                      band=Band.strong))  # fmt: skip
    w.db.flush()
    ask(Band.weak, "How would you add paging?")  # latest answer: the node is weak
    w.db.flush()  # the test session doesn't autoflush the text edits
    [item] = candidates(w.db, w.alice.id, w.repo.id)
    assert item.band == Band.weak
    assert item.missed == [
        "How would you add paging?",
        "What if the input is empty?",
        "Why a list here?",
    ]


def test_missed_is_capped(w):
    a = w.symbol()
    f = w.feature(a)
    for i in range(5):
        w.db.get(m.Question, w.answer(a, Band.weak, f).question_id).text = f"q{i}"
    w.db.flush()
    [item] = candidates(w.db, w.alice.id, w.repo.id)
    assert item.missed == ["q4", "q3", "q2"]


def test_other_users_answers_are_ignored(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.strong, f, session=w.session(user=w.bob))
    [item] = candidates(w.db, w.alice.id, w.repo.id)
    assert item.band == Band.not_yet


# --- GET /api/repos/{id}/report ---------------------------------------------------------------


def test_report_shape_and_bands(w, client_as):
    a, b, c = w.symbol(), w.symbol(), w.symbol()
    f1 = w.feature(a, b)
    f2 = w.feature(c)
    w.answer(a, Band.partial, f1)
    w.answer(c, Band.strong, f2)
    w.db.commit()

    r = client_as("alice").get(f"/api/repos/{w.repo.id}/report", params={"budget": 45})
    assert r.status_code == 200
    body = r.json()
    assert body["budget_min"] == 45
    by_id = {feat["id"]: feat for feat in body["features"]}
    assert by_id[f1.id]["band"] == "partial"
    assert by_id[f1.id]["band_counts"] == {"strong": 0, "partial": 1, "weak": 0, "not_yet": 1}
    assert by_id[f1.id]["nodes"] == [
        {"symbol_id": a.id, "band": "partial"},
        {"symbol_id": b.id, "band": "not_yet"},
    ]
    assert by_id[f2.id]["band"] == "strong"
    assert [i["symbol_id"] for i in body["review_path"]] == [b.id, a.id]
    item = body["review_path"][0]
    assert set(item) == {"symbol_id", "qualname", "path", "start_line", "band", "est_min", "missed"}
    assert item["path"] == "a.py"
    assert "%" not in r.text  # no readiness percentage (spec)


def test_report_default_budget_is_20(w, client_as):
    nodes = [w.symbol() for _ in range(5)]
    w.feature(*nodes)  # 5 x not_yet 6 min = 30 > 20
    w.db.commit()
    body = client_as("alice").get(f"/api/repos/{w.repo.id}/report").json()
    assert body["budget_min"] == 20
    assert len(body["review_path"]) == 3


@pytest.mark.parametrize("budget", [0, -5, 481, "x"])
def test_report_rejects_bad_budget(w, client_as, budget):
    w.db.commit()
    r = client_as("alice").get(f"/api/repos/{w.repo.id}/report", params={"budget": budget})
    assert r.status_code == 422


def test_report_is_owner_only(w, client_as):
    admin = m.User(username="root", password_hash="x", role=m.Role.admin, display_name="r")
    prof = m.User(username="prof", password_hash="x", role=m.Role.instructor, display_name="p")
    w.db.add_all([admin, prof])
    w.db.flush()
    w.db.add(m.Enrollment(course_id=w.course.id, user_id=prof.id, course_role="instructor"))
    w.db.commit()
    for who in ("bob", "root", "prof"):
        r = client_as(who).get(f"/api/repos/{w.repo.id}/report")
        assert r.status_code == 404, who
    assert client_as("alice").get("/api/repos/999999/report").status_code == 404


def test_report_needs_sign_in(w):
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).get(f"/api/repos/{w.repo.id}/report").status_code == 401
