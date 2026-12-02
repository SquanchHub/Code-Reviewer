from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database import Base

if TYPE_CHECKING:
    from .course import Course
    from .rag import AiAnswerAttempt, AiAnswerCitation
    from .user import User


class Category(Base):
    """A staff-managed tag questions can be filed under (per course)."""

    __tablename__ = "categories"
    __table_args__ = (
        UniqueConstraint("course_id", "name", name="uq_category_course_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    course: Mapped[Course] = relationship("Course", back_populates="categories")
    question_links: Mapped[list[QuestionCategory]] = relationship(
        "QuestionCategory", back_populates="category", cascade="all, delete-orphan"
    )


class Question(Base):
    """The root of a Q&A thread: a student's question plus every reply."""

    __tablename__ = "questions"
    __table_args__ = (Index("ix_questions_course_status", "course_id", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    course_id: Mapped[int] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    author_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        Enum("OPEN", "CLOSED", name="question_status"), default="OPEN", nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )

    course: Mapped[Course] = relationship("Course", back_populates="questions")
    author: Mapped[User] = relationship(
        "User", back_populates="questions", foreign_keys=[author_user_id]
    )
    closed_by: Mapped[User | None] = relationship(
        "User", foreign_keys=[closed_by_user_id]
    )
    category_links: Mapped[list[QuestionCategory]] = relationship(
        "QuestionCategory", back_populates="question", cascade="all, delete-orphan"
    )
    # created_at has one-second resolution, so id breaks ties (§5).
    posts: Mapped[list[Post]] = relationship(
        "Post",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="[Post.created_at, Post.id]",
    )
    # None for questions created before 003, which got no attempt (§5).
    ai_attempt: Mapped[AiAnswerAttempt | None] = relationship(
        "AiAnswerAttempt", uselist=False, viewonly=True
    )


class QuestionCategory(Base):
    """Many-to-many: a question can carry more than one category tag."""

    __tablename__ = "question_categories"

    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True
    )
    category_id: Mapped[int] = mapped_column(
        ForeignKey("categories.id", ondelete="CASCADE"), primary_key=True
    )

    question: Mapped[Question] = relationship(
        "Question", back_populates="category_links"
    )
    category: Mapped[Category] = relationship(
        "Category", back_populates="question_links"
    )


class Post(Base):
    """
    A single entry in a question's thread: either an ANSWER (attempts to
    resolve the question; can be marked accepted by staff regardless of who
    wrote it) or a FOLLOWUP (plain running discussion, never accepted).

    `author_role` snapshots the author's course role (STUDENT/STAFF) at the
    moment of posting, so a "staff answer" badge never retroactively changes
    if that person's course access is later revoked or altered.

    `AI` posts have no author, and only they may (design-rag.md §5): the
    CHECK constraint enforces it, and `ai_question_id` (a virtual generated
    column with a unique key) allows at most one AI post per question. No
    HTTP route can create one, because `AI` is not a course role. Staff can
    hide an AI post from students without deleting anything (§6.10).
    """

    __tablename__ = "posts"
    __table_args__ = (
        Index("ix_posts_question_created", "question_id", "created_at"),
        CheckConstraint(
            "(author_role = 'AI') = (author_user_id IS NULL)",
            name="ck_posts_ai_author",
        ),
        UniqueConstraint("ai_question_id", name="uq_posts_one_ai_answer"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    question_id: Mapped[int] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=False
    )
    author_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    author_role: Mapped[str] = mapped_column(
        Enum("STUDENT", "STAFF", "AI", name="post_author_role"), nullable=False
    )
    kind: Mapped[str] = mapped_column(
        Enum("ANSWER", "FOLLOWUP", name="post_kind"), nullable=False
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    is_accepted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    accepted_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    is_hidden: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0", nullable=False
    )
    hidden_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id"), nullable=True
    )
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Read-only: MySQL computes it, SQLAlchemy never writes it.
    ai_question_id: Mapped[int | None] = mapped_column(
        Integer,
        Computed("IF(author_role = 'AI', question_id, NULL)", persisted=False),
        nullable=True,
    )

    question: Mapped[Question] = relationship("Question", back_populates="posts")
    author: Mapped[User | None] = relationship(
        "User", back_populates="posts", foreign_keys=[author_user_id]
    )
    accepted_by: Mapped[User | None] = relationship(
        "User", foreign_keys=[accepted_by_user_id]
    )
    hidden_by: Mapped[User | None] = relationship(
        "User", foreign_keys=[hidden_by_user_id]
    )
    citations: Mapped[list[AiAnswerCitation]] = relationship(
        "AiAnswerCitation", order_by="AiAnswerCitation.rank", viewonly=True
    )
