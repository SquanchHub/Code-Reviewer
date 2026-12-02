"""
Historical Q&A pairs (docs/design-rag.md §8.4).

Historical Q&A is not a stored resource: every ingestion run reads the
course's threads straight from the database and builds one atomic pair per
eligible thread.

- **Eligible:** the thread is CLOSED or has an accepted ANSWER.
- **Answer side:** the accepted answer if a human wrote it (a student answer
  that staff accepted counts); otherwise every human STAFF ANSWER, in order.
  AI posts and FOLLOWUPs are never used. An eligible thread with no such
  answer is skipped as `skipped_no_verified_answer`: closing a thread doesn't
  make a student's answer verified.
- **Size:** a pair over RAG_PAIR_MAX_TOKENS (generator tokens, since the pair
  goes whole into the generation context) is skipped as `skipped_oversized`.
  A pair is never split or truncated.
- **Index key:** the question (title + body). A key over the window size gets
  several sliding key windows; each becomes its own Chroma entry with the
  same `pair_id` and the full pair text as its document (§9.1).
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ...models.qa import Post, Question
from .chunking import window_spans
from .tokenization import count_content_tokens, count_generator_tokens

# Human post authors. The AI role arrives with migration 003 (T5); anything
# not listed here, AI included, is excluded.
HUMAN_ROLES = frozenset({"STUDENT", "STAFF"})


@dataclass(frozen=True)
class PostRow:
    author_role: str
    kind: str
    body: str
    is_accepted: bool


@dataclass(frozen=True)
class ThreadRow:
    question_id: int
    title: str
    body: str
    status: str
    posts: tuple[PostRow, ...]  # in posting order


@dataclass(frozen=True)
class QaPair:
    question_id: int
    title: str
    body: str
    text: str  # the full pair: what is stored, returned, prompted and cited
    key_windows: tuple[str, ...]  # what is embedded

    @property
    def pair_id(self) -> str:
        return f"qa-{self.question_id}"


def pair_text(title: str, body: str, answers: Iterable[str]) -> str:
    return f"Q: {title}\n\n{body}\n\nA: " + "\n\n".join(answers)


def _answers(thread: ThreadRow) -> list[str] | None:
    """The answer side, or None when the thread isn't eligible at all."""
    answers = [p for p in thread.posts if p.kind == "ANSWER"]
    accepted = [p for p in answers if p.is_accepted]
    if thread.status != "CLOSED" and not accepted:
        return None
    human_accepted = [p for p in accepted if p.author_role in HUMAN_ROLES]
    if human_accepted:
        return [human_accepted[0].body]
    return [p.body for p in answers if p.author_role == "STAFF"]


def _key_windows(key: str, size: int, overlap: int) -> tuple[str, ...]:
    if count_content_tokens(key) <= size:
        return (key,)
    return tuple(key[a:b] for a, b in window_spans(key, 0, len(key), size, overlap))


def build_pairs(
    threads: Iterable[ThreadRow],
    *,
    window_size: int,
    window_overlap: int,
    max_pair_tokens: int,
) -> tuple[list[QaPair], dict[str, int]]:
    """One pair per eligible thread with a verified answer, by question id,
    and the counts of eligible threads skipped by reason."""
    pairs: list[QaPair] = []
    skipped: Counter = Counter()
    for thread in sorted(threads, key=lambda t: t.question_id):
        answers = _answers(thread)
        if answers is None:
            continue
        if not answers:
            skipped["skipped_no_verified_answer"] += 1
            continue
        text = pair_text(thread.title, thread.body, answers)
        if count_generator_tokens(text) > max_pair_tokens:
            skipped["skipped_oversized"] += 1
            continue
        key = f"{thread.title}\n\n{thread.body}"
        pairs.append(
            QaPair(
                thread.question_id,
                thread.title,
                thread.body,
                text,
                _key_windows(key, window_size, window_overlap),
            )
        )
    return pairs, dict(skipped)


def qa_source_ref(pairs: Iterable[QaPair]) -> str:
    """`{count}:{sha256}` over the included pairs, independent of order (§8.4)."""
    lines = sorted(
        f"{p.question_id}\t{hashlib.sha256(p.text.encode('utf-8')).hexdigest()}\n"
        for p in pairs
    )
    digest = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()
    return f"{len(lines)}:{digest}"


async def load_threads(db: AsyncSession, course_id: int) -> list[ThreadRow]:
    """The course's candidate threads: CLOSED, or with an accepted ANSWER."""
    accepted = exists().where(
        Post.question_id == Question.id,
        Post.kind == "ANSWER",
        Post.is_accepted.is_(True),
    )
    result = await db.execute(
        select(Question)
        .where(
            Question.course_id == course_id, or_(Question.status == "CLOSED", accepted)
        )
        .options(selectinload(Question.posts))
        .order_by(Question.id)
    )
    return [
        ThreadRow(
            q.id,
            q.title,
            q.body,
            q.status,
            tuple(
                PostRow(p.author_role, p.kind, p.body, p.is_accepted)
                for p in sorted(q.posts, key=lambda p: (p.created_at, p.id))
            ),
        )
        for q in result.scalars()
    ]
