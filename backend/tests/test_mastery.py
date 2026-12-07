"""V-4: ``app.mastery`` on hand-built answers (workplan §3 F2, §4.2).

F2: a node's colour is the band of the user's latest scored answer (highest answer id, band not
NULL) on a question whose ``symbol_id`` is that node. A feature's band is the lowest band among
its asked nodes (strong > partial > weak > not_yet), ``not_yet`` if none was asked.
"""

from __future__ import annotations

import itertools

import pytest
from sqlalchemy import select

from app import mastery
from app import models as m
from app.models import Band

_ids = itertools.count(1)


class World:
    """One course, two students, a repo per student. Builders add symbols, features, answers."""

    def __init__(self, db):
        self.db = db
        self.course = m.Course(code="CS 1", term="F26", name="Course")
        self.alice = self.user("alice")
        self.bob = self.user("bob")
        db.add(self.course)
        db.flush()
        self.repo = self.repo_for(self.alice)
        self.file = self.file_in(self.repo)

    def user(self, name: str) -> m.User:
        u = m.User(username=name, password_hash="x", role=m.Role.student, display_name=name)
        self.db.add(u)
        return u

    def repo_for(self, owner: m.User) -> m.Repo:
        self.db.flush()
        r = m.Repo(owner_id=owner.id, course_id=self.course.id, name="r", status="ready")
        self.db.add(r)
        self.db.flush()
        return r

    def file_in(self, repo: m.Repo) -> m.RepoFile:
        f = m.RepoFile(repo_id=repo.id, path="a.py", sha256="0" * 64, line_count=99, content="")
        self.db.add(f)
        self.db.flush()
        return f

    def symbol(self, repo: m.Repo | None = None, file: m.RepoFile | None = None) -> m.Symbol:
        repo, file = repo or self.repo, file or self.file
        s = m.Symbol(
            repo_id=repo.id, file_id=file.id, qualname=f"a.f{next(_ids)}", kind="function",
            start_line=1, end_line=2,
        )  # fmt: skip
        self.db.add(s)
        self.db.flush()
        return s

    def feature(self, *nodes: m.Symbol, repo: m.Repo | None = None) -> m.Feature:
        repo = repo or self.repo
        f = m.Feature(repo_id=repo.id, entry_symbol_id=nodes[0].id)
        self.db.add(f)
        self.db.flush()
        for depth, node in enumerate(nodes):
            self.db.add(m.FeatureSymbol(feature_id=f.id, symbol_id=node.id, depth=depth))
        self.db.flush()
        return f

    def session(self, user: m.User | None = None, repo: m.Repo | None = None, **kw):
        s = m.ReviewSession(
            repo_id=(repo or self.repo).id, user_id=(user or self.alice).id, time_budget_min=20,
            **kw,
        )  # fmt: skip
        self.db.add(s)
        self.db.flush()
        return s

    def answer(
        self, node: m.Symbol, band: Band | None, feature: m.Feature, session=None
    ) -> m.Answer:
        q = m.Question(
            repo_id=node.repo_id, feature_id=feature.id, symbol_id=node.id, type="why", text="?",
            cite_file_id=node.file_id, cite_start=1, cite_end=2, verified=True,
        )  # fmt: skip
        self.db.add(q)
        self.db.flush()
        a = m.Answer(
            session_id=(session or self.default_session).id, question_id=q.id, text="t", band=band
        )
        self.db.add(a)
        self.db.flush()
        return a

    @property
    def default_session(self) -> m.ReviewSession:
        if not hasattr(self, "_session"):
            self._session = self.session()
        return self._session

    def bands(self, user: m.User | None = None) -> dict[int, Band]:
        rows = self.db.scalars(
            select(m.Mastery).where(m.Mastery.user_id == (user or self.alice).id)
        ).all()
        return {row.feature_id: row.band for row in rows}

    def recompute(self, user: m.User | None = None, repo: m.Repo | None = None) -> None:
        mastery.recompute_mastery(self.db, (user or self.alice).id, (repo or self.repo).id)


@pytest.fixture
def w(db) -> World:
    return World(db)


# --- feature band (F2) -----------------------------------------------------------------------


def test_feature_with_no_answers_is_not_yet(w):
    f = w.feature(w.symbol(), w.symbol())
    w.recompute()
    assert w.bands() == {f.id: Band.not_yet}


def test_one_scored_node_sets_the_band(w):
    a, b = w.symbol(), w.symbol()
    f = w.feature(a, b)
    w.answer(a, Band.strong, f)
    w.recompute()
    # b was never asked, so it doesn't pull the band down to not_yet.
    assert w.bands() == {f.id: Band.strong}


@pytest.mark.parametrize(
    ("node_bands", "expected"),
    [
        ([Band.strong, Band.partial], Band.partial),
        ([Band.strong, Band.weak, Band.partial], Band.weak),
        ([Band.partial, Band.not_yet], Band.not_yet),
        ([Band.strong, Band.strong], Band.strong),
    ],
)
def test_feature_band_is_the_lowest_asked_node(w, node_bands, expected):
    nodes = [w.symbol() for _ in node_bands]
    f = w.feature(*nodes)
    for node, band in zip(nodes, node_bands, strict=True):
        w.answer(node, band, f)
    w.recompute()
    assert w.bands() == {f.id: expected}


def test_latest_scored_answer_wins_per_node(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.weak, f)
    w.answer(a, Band.strong, f)
    w.recompute()
    assert w.bands() == {f.id: Band.strong}

    w.answer(a, Band.partial, f)  # a later, worse answer replaces it
    w.recompute()
    assert w.bands() == {f.id: Band.partial}


def test_unscored_answers_are_ignored(w):
    a, b = w.symbol(), w.symbol()
    f = w.feature(a, b)
    w.answer(a, Band.strong, f)
    w.answer(a, None, f)  # F6: not scored (model failure) - doesn't replace the strong answer
    w.answer(b, None, f)  # b has only an unscored answer: not "asked"
    w.recompute()
    assert w.bands() == {f.id: Band.strong}


def test_latest_is_by_answer_order_across_sessions(w):
    a = w.symbol()
    f = w.feature(a)
    first = w.session(status="ended")
    second = w.session()  # still active: its answers count too, like the graph's node colours
    w.answer(a, Band.strong, f, session=first)
    w.answer(a, Band.weak, f, session=second)
    w.recompute()
    assert w.bands() == {f.id: Band.weak}


def test_node_colour_is_shared_by_every_feature_containing_it(w):
    shared, other = w.symbol(), w.symbol()
    f1 = w.feature(shared, other)
    f2 = w.feature(other, shared)
    w.answer(shared, Band.weak, f1)  # asked through f1 only
    w.recompute()
    assert w.bands() == {f1.id: Band.weak, f2.id: Band.weak}


def test_only_the_feature_nodes_count(w):
    inside, outside = w.symbol(), w.symbol()
    f = w.feature(inside)
    g = w.feature(outside)
    w.answer(outside, Band.weak, g)
    w.answer(inside, Band.strong, f)
    w.recompute()
    assert w.bands() == {f.id: Band.strong, g.id: Band.weak}


# --- rows written ----------------------------------------------------------------------------


def test_every_feature_of_the_repo_gets_a_row(w):
    a, b, c = w.symbol(), w.symbol(), w.symbol()
    f1, f2, f3 = w.feature(a), w.feature(b), w.feature(c)
    w.answer(a, Band.partial, f1)
    w.recompute()
    assert w.bands() == {f1.id: Band.partial, f2.id: Band.not_yet, f3.id: Band.not_yet}


def test_recompute_updates_rows_in_place(w):
    a = w.symbol()
    f = w.feature(a)
    w.recompute()
    w.answer(a, Band.strong, f)
    w.recompute()
    w.recompute()  # idempotent
    rows = w.db.scalars(select(m.Mastery)).all()
    assert [(r.user_id, r.feature_id, r.band) for r in rows] == [(w.alice.id, f.id, Band.strong)]


def test_a_band_change_on_the_answer_is_picked_up(w):
    # V-6: an instructor's "change" on a flag rewrites answers.band, then recomputes.
    a = w.symbol()
    f = w.feature(a)
    ans = w.answer(a, Band.weak, f)
    w.recompute()
    ans.band = Band.strong
    w.recompute()
    assert w.bands() == {f.id: Band.strong}


def test_recompute_flushes_but_leaves_the_commit_to_the_caller(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.strong, f)
    w.recompute()
    assert w.bands() == {f.id: Band.strong}  # visible in this transaction
    w.db.rollback()
    assert w.db.scalars(select(m.Mastery)).all() == []


def test_repo_with_no_features_writes_nothing(w):
    w.recompute()
    assert w.db.scalars(select(m.Mastery)).all() == []


# --- isolation -------------------------------------------------------------------------------


def test_other_users_answers_never_count(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.strong, f, session=w.session(user=w.bob))  # bob's session on alice's repo
    w.recompute()
    assert w.bands() == {f.id: Band.not_yet}
    assert w.bands(w.bob) == {}


def test_other_repos_are_untouched(w):
    a = w.symbol()
    f = w.feature(a)
    bob_repo = w.repo_for(w.bob)
    bob_file = w.file_in(bob_repo)
    b = w.symbol(bob_repo, bob_file)
    g = w.feature(b, repo=bob_repo)
    w.answer(b, Band.weak, g, session=w.session(user=w.bob, repo=bob_repo))
    w.recompute(w.bob, bob_repo)
    assert w.bands(w.bob) == {g.id: Band.weak}
    assert w.bands() == {}  # alice's repo wasn't recomputed
    assert f.id not in w.bands(w.bob)


# --- band_counts -----------------------------------------------------------------------------


def test_band_counts_has_every_band(w):
    assert mastery.band_counts(w.db, w.alice.id, w.repo.id) == {
        "strong": 0, "partial": 0, "weak": 0, "not_yet": 0,
    }  # fmt: skip


def test_band_counts_counts_features_by_mastery_band(w):
    nodes = [w.symbol() for _ in range(5)]
    feats = [w.feature(n) for n in nodes]
    bands = [Band.strong, Band.strong, Band.weak, None, None]
    for node, feat, band in zip(nodes, feats, bands, strict=True):
        if band:
            w.answer(node, band, feat)
    w.recompute()
    assert mastery.band_counts(w.db, w.alice.id, w.repo.id) == {
        "strong": 2, "partial": 0, "weak": 1, "not_yet": 2,
    }  # fmt: skip


def test_band_counts_treats_features_never_recomputed_as_not_yet(w):
    a, b = w.symbol(), w.symbol()
    f = w.feature(a)
    w.answer(a, Band.partial, f)
    w.recompute()
    w.feature(b)  # added after the last recompute (no mastery row yet)
    assert mastery.band_counts(w.db, w.alice.id, w.repo.id) == {
        "strong": 0, "partial": 1, "weak": 0, "not_yet": 1,
    }  # fmt: skip


def test_band_counts_is_per_user(w):
    a = w.symbol()
    f = w.feature(a)
    w.answer(a, Band.strong, f)
    w.recompute()
    assert mastery.band_counts(w.db, w.bob.id, w.repo.id)["strong"] == 0
    assert mastery.band_counts(w.db, w.bob.id, w.repo.id)["not_yet"] == 1
