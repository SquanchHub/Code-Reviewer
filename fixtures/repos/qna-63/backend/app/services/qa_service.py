from __future__ import annotations

from datetime import datetime, timezone

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..common.exceptions import ConflictError, NotFoundError
from ..models.course import Course
from ..models.qa import Category, Post, Question, QuestionCategory
from ..models.rag import AiAnswerAttempt, AiAnswerCitation
from ..models.user import User
from ..schemas.qa import CategoryCreate, CategoryUpdate, PostCreate, QuestionCreate
from .rag.citations import citation_view

logger = structlog.get_logger()


def display_name(user: User) -> str:
    return user.display_name or user.username or user.netid or "Unknown"


def author_summary(user: User) -> dict:
    return {"id": user.id, "display_name": display_name(user)}


# Serializers take `viewer_is_staff`: the caller's *effective* course role is
# STAFF (design-rag.md §6.1). Staff-only keys are added only for staff and
# are otherwise absent, not null; the routes drop unset keys
# (`response_model_exclude_unset`). Hidden AI posts are omitted entirely for
# everyone else, including from post_count and has_accepted_answer (§6.10).


def serialize_citation(citation: AiAnswerCitation) -> dict:
    if citation.target_kind == "external":
        target: dict = {"kind": "external", "url": citation.open_url}
    elif citation.target_kind == "thread":
        target = {"kind": "thread", "question_id": citation.question_id}
    else:
        target = {
            "kind": "app_file",
            "citation_id": citation.id,
            "view": citation_view(citation.resource_type),
        }
        if citation.line_start is not None and citation.line_end is not None:
            target["lines"] = {"start": citation.line_start, "end": citation.line_end}
        if citation.page is not None:
            target["page"] = citation.page
    return {
        "rank": citation.rank,
        "resource_type": citation.resource_type,
        "label": citation.label,
        "excerpt": citation.excerpt,
        "open": target,
    }


def serialize_attempt(attempt: AiAnswerAttempt) -> dict:
    return {
        "status": attempt.status,
        "error_code": attempt.error_code,
        "ingestion_profile": attempt.ingestion_profile,
        "embedding_model": attempt.embedding_model,
        "generation_model": attempt.generation_model,
        "threshold_used": attempt.threshold_used,
        "top_similarity": attempt.top_similarity,
        "truncated": attempt.truncated,
        "query_truncated": attempt.query_truncated,
        "finished_at": attempt.finished_at,
    }


def ai_pending(question: Question) -> bool:
    """Exactly `status IN ('pending', 'running')`; no attempt row is False (§5)."""
    attempt = question.ai_attempt
    return attempt is not None and attempt.status in ("pending", "running")


def visible_posts(question: Question, *, viewer_is_staff: bool) -> list[Post]:
    if viewer_is_staff:
        return list(question.posts)
    return [p for p in question.posts if not p.is_hidden]


def serialize_post(post: Post, *, viewer_is_staff: bool) -> dict:
    data = {
        "id": post.id,
        "question_id": post.question_id,
        # None exactly for AI posts (§5).
        "author": author_summary(post.author) if post.author else None,
        "author_role": post.author_role,
        "kind": post.kind,
        "body": post.body,
        "is_accepted": post.is_accepted,
        "accepted_by": author_summary(post.accepted_by) if post.accepted_by else None,
        "accepted_at": post.accepted_at,
        "created_at": post.created_at,
        "citations": [serialize_citation(c) for c in post.citations],
    }
    if viewer_is_staff:
        data["is_hidden"] = post.is_hidden
        data["hidden_by"] = author_summary(post.hidden_by) if post.hidden_by else None
        data["hidden_at"] = post.hidden_at
    return data


def serialize_question_summary(question: Question, *, viewer_is_staff: bool) -> dict:
    posts = visible_posts(question, viewer_is_staff=viewer_is_staff)
    return {
        "id": question.id,
        "course_id": question.course_id,
        "title": question.title,
        "status": question.status,
        "author": author_summary(question.author),
        "categories": [link.category for link in question.category_links],
        "post_count": len(posts),
        "has_accepted_answer": any(p.is_accepted for p in posts),
        "created_at": question.created_at,
        "updated_at": question.updated_at,
    }


def serialize_question_detail(question: Question, *, viewer_is_staff: bool) -> dict:
    posts = visible_posts(question, viewer_is_staff=viewer_is_staff)
    data = {
        "id": question.id,
        "course_id": question.course_id,
        "title": question.title,
        "body": question.body,
        "status": question.status,
        "author": author_summary(question.author),
        "categories": [link.category for link in question.category_links],
        "posts": [serialize_post(p, viewer_is_staff=viewer_is_staff) for p in posts],
        "closed_by": author_summary(question.closed_by) if question.closed_by else None,
        "closed_at": question.closed_at,
        "created_at": question.created_at,
        "updated_at": question.updated_at,
        "ai_pending": ai_pending(question),
    }
    if viewer_is_staff:
        attempt = question.ai_attempt
        data["ai_attempt"] = serialize_attempt(attempt) if attempt else None
    return data


def _question_load_options():
    return (
        selectinload(Question.author),
        selectinload(Question.closed_by),
        selectinload(Question.category_links).selectinload(QuestionCategory.category),
        selectinload(Question.posts).selectinload(Post.author),
        selectinload(Question.posts).selectinload(Post.accepted_by),
        selectinload(Question.posts).selectinload(Post.hidden_by),
        selectinload(Question.posts).selectinload(Post.citations),
        selectinload(Question.ai_attempt),
    )


# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


async def list_categories(db: AsyncSession, course_id: int) -> list[Category]:
    result = await db.execute(
        select(Category).where(Category.course_id == course_id).order_by(Category.name)
    )
    return list(result.scalars().all())


async def create_category(
    db: AsyncSession, course_id: int, data: CategoryCreate
) -> Category:
    existing = await db.execute(
        select(Category).where(
            Category.course_id == course_id, Category.name == data.name
        )
    )
    if existing.scalar_one_or_none():
        raise ConflictError(
            f"A category named '{data.name}' already exists in this course"
        )

    category = Category(
        course_id=course_id, name=data.name, description=data.description
    )
    db.add(category)
    await db.flush()
    await db.refresh(category)
    return category


async def update_category(
    db: AsyncSession, course_id: int, category_id: int, data: CategoryUpdate
) -> Category:
    result = await db.execute(
        select(Category).where(
            Category.id == category_id, Category.course_id == course_id
        )
    )
    category = result.scalar_one_or_none()
    if not category:
        raise NotFoundError(f"Category {category_id} not found")
    if data.name is not None:
        category.name = data.name
    if data.description is not None:
        category.description = data.description
    return category


async def delete_category(db: AsyncSession, course_id: int, category_id: int) -> None:
    result = await db.execute(
        select(Category).where(
            Category.id == category_id, Category.course_id == course_id
        )
    )
    category = result.scalar_one_or_none()
    if not category:
        raise NotFoundError(f"Category {category_id} not found")
    await db.delete(category)


# ---------------------------------------------------------------------------
# Questions (threads)
# ---------------------------------------------------------------------------


async def _get_question(db: AsyncSession, course_id: int, question_id: int) -> Question:
    # populate_existing() forces a refresh of already-loaded relationships.
    # Several call sites (create_post, set_post_accepted, close/reopen) fetch
    # the same Question twice within one request — once to check state,
    # once to build the response after a write — and without this, the
    # second fetch would return the identity-mapped object with its
    # `.posts` collection still cached from the first (now-stale) load.
    result = await db.execute(
        select(Question)
        .options(*_question_load_options())
        .where(Question.id == question_id, Question.course_id == course_id)
        .execution_options(populate_existing=True)
    )
    question = result.scalar_one_or_none()
    if not question:
        raise NotFoundError(f"Question {question_id} not found in course {course_id}")
    return question


async def list_questions(
    db: AsyncSession,
    course_id: int,
    category_id: int | None = None,
    status: str | None = None,
    q: str | None = None,
) -> list[Question]:
    query = (
        select(Question)
        .options(*_question_load_options())
        .where(Question.course_id == course_id)
        .order_by(Question.created_at.desc())
    )
    if category_id is not None:
        query = query.join(QuestionCategory).where(
            QuestionCategory.category_id == category_id
        )
    if status is not None:
        query = query.where(Question.status == status)
    if q:
        like = f"%{q}%"
        query = query.where(or_(Question.title.like(like), Question.body.like(like)))

    result = await db.execute(query)
    return list(result.unique().scalars().all())


async def get_question(db: AsyncSession, course_id: int, question_id: int) -> Question:
    return await _get_question(db, course_id, question_id)


async def create_question(
    db: AsyncSession,
    course_id: int,
    author: User,
    data: QuestionCreate,
    *,
    ai_attempt_status: str | None = None,
) -> Question:
    """Insert the question and its category links, and, when given, its AI
    attempt row in the same transaction (design-rag.md §6.4). The caller
    commits, so the question and the attempt become durable together.
    """
    if data.category_ids:
        result = await db.execute(
            select(Category.id).where(
                Category.course_id == course_id, Category.id.in_(data.category_ids)
            )
        )
        found = set(result.scalars().all())
        missing = set(data.category_ids) - found
        if missing:
            raise NotFoundError(
                f"Unknown category id(s) for this course: {sorted(missing)}"
            )

    question = Question(
        course_id=course_id,
        author_user_id=author.id,
        title=data.title,
        body=data.body,
    )
    db.add(question)
    await db.flush()

    for category_id in data.category_ids:
        db.add(QuestionCategory(question_id=question.id, category_id=category_id))
    if ai_attempt_status is not None:
        db.add(AiAnswerAttempt(question_id=question.id, status=ai_attempt_status))

    await db.flush()
    logger.info("question_created", question_id=question.id, course_id=course_id)
    return await _get_question(db, course_id, question.id)


# ---------------------------------------------------------------------------
# Posts (answers + follow-ups)
# ---------------------------------------------------------------------------


async def create_post(
    db: AsyncSession,
    course_id: int,
    question_id: int,
    author: User,
    author_role: str,
    data: PostCreate,
) -> Question:
    question = await _get_question(db, course_id, question_id)
    if question.status == "CLOSED":
        raise ConflictError("This question's thread is closed to new posts")

    post = Post(
        question_id=question.id,
        author_user_id=author.id,
        author_role=author_role,
        kind=data.kind,
        body=data.body,
    )
    db.add(post)
    await db.flush()
    logger.info(
        "post_created",
        question_id=question.id,
        post_id=post.id,
        kind=data.kind,
        author_role=author_role,
    )
    return await _get_question(db, course_id, question_id)


async def set_post_accepted(
    db: AsyncSession,
    course_id: int,
    question_id: int,
    post_id: int,
    staff_user: User,
    is_accepted: bool,
) -> Question:
    question = await _get_question(db, course_id, question_id)
    target = next((p for p in question.posts if p.id == post_id), None)
    if not target:
        raise NotFoundError(f"Post {post_id} not found in question {question_id}")
    if target.kind != "ANSWER":
        raise ConflictError("Only ANSWER posts can be marked accepted")

    if is_accepted:
        # At most one accepted post per question.
        for p in question.posts:
            if p.id != target.id and p.is_accepted:
                p.is_accepted = False
                p.accepted_by_user_id = None
                p.accepted_at = None
        target.is_accepted = True
        target.accepted_by_user_id = staff_user.id
        target.accepted_at = datetime.now(timezone.utc)
    else:
        target.is_accepted = False
        target.accepted_by_user_id = None
        target.accepted_at = None

    await db.flush()
    logger.info(
        "post_accept_toggled",
        question_id=question_id,
        post_id=post_id,
        is_accepted=is_accepted,
    )
    return await _get_question(db, course_id, question_id)


async def set_post_hidden(
    db: AsyncSession,
    course_id: int,
    question_id: int,
    post_id: int,
    staff_user: User,
    is_hidden: bool,
) -> Question:
    """Hide or unhide an AI post (design-rag.md §6.10).

    AI posts only; anything else is 409. Deletes nothing: the post, its
    citations, its attempt and its unique AI slot all stay. Never touches the
    acceptance fields. Hiding an already-hidden post keeps who hid it and when.
    """
    question = await _get_question(db, course_id, question_id)
    target = next((p for p in question.posts if p.id == post_id), None)
    if not target:
        raise NotFoundError(f"Post {post_id} not found in question {question_id}")
    if target.author_role != "AI":
        raise ConflictError("Only AI-generated posts can be hidden")

    if is_hidden and not target.is_hidden:
        target.is_hidden = True
        target.hidden_by_user_id = staff_user.id
        target.hidden_at = datetime.now(timezone.utc)
    elif not is_hidden:
        target.is_hidden = False
        target.hidden_by_user_id = None
        target.hidden_at = None

    await db.flush()
    logger.info(
        "post_hidden_toggled",
        question_id=question_id,
        post_id=post_id,
        is_hidden=is_hidden,
        staff_user_id=staff_user.id,
    )
    return await _get_question(db, course_id, question_id)


# ---------------------------------------------------------------------------
# Closing / reopening a thread
# ---------------------------------------------------------------------------


async def close_question(
    db: AsyncSession, course_id: int, question_id: int, staff_user: User
) -> Question:
    question = await _get_question(db, course_id, question_id)
    if question.status == "CLOSED":
        raise ConflictError("This question's thread is already closed")
    question.status = "CLOSED"
    question.closed_at = datetime.now(timezone.utc)
    question.closed_by_user_id = staff_user.id
    await db.flush()
    logger.info("question_closed", question_id=question_id, closed_by=staff_user.id)
    return await _get_question(db, course_id, question_id)


async def reopen_question(
    db: AsyncSession, course_id: int, question_id: int, staff_user: User
) -> Question:
    question = await _get_question(db, course_id, question_id)
    if question.status == "OPEN":
        raise ConflictError("This question's thread is already open")
    question.status = "OPEN"
    question.closed_at = None
    question.closed_by_user_id = None
    await db.flush()
    logger.info("question_reopened", question_id=question_id, reopened_by=staff_user.id)
    return await _get_question(db, course_id, question_id)


# ---------------------------------------------------------------------------
# Course lookup used by GET /courses (basic existence check)
# ---------------------------------------------------------------------------


async def get_course(db: AsyncSession, course_id: int) -> Course:
    course = await db.get(Course, course_id)
    if not course:
        raise NotFoundError(f"Course {course_id} not found")
    return course
