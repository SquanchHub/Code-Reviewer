from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Categories
# ---------------------------------------------------------------------------


class CategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field("", max_length=1000)


class CategoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(None, min_length=1, max_length=100)
    description: str | None = Field(None, max_length=1000)


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    course_id: int
    name: str
    description: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------


class QuestionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(..., min_length=1, max_length=255)
    body: str = Field(..., min_length=1, max_length=10000)
    category_ids: list[int] = Field(..., min_length=1)


class AuthorSummary(BaseModel):
    id: str
    display_name: str


class QuestionSummary(BaseModel):
    id: int
    course_id: int
    title: str
    status: str
    author: AuthorSummary
    categories: list[CategoryResponse]
    post_count: int
    has_accepted_answer: bool
    created_at: datetime
    updated_at: datetime


# ---------------------------------------------------------------------------
# Posts (answers + follow-ups within a question's thread)
# ---------------------------------------------------------------------------


class PostCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(..., pattern="^(ANSWER|FOLLOWUP)$")
    body: str = Field(..., min_length=1, max_length=10000)


# Citations on AI posts (design-rag.md §6.1, §9.3). `open` says how the
# frontend opens the source: an anchored external link, an app-served file
# through a citation ticket (§9.4), or another thread in the same course.


class ExternalOpen(BaseModel):
    kind: Literal["external"]
    url: str


class CitationLines(BaseModel):
    start: int
    end: int


class AppFileOpen(BaseModel):
    kind: Literal["app_file"]
    citation_id: int
    view: Literal["text", "lines", "pdf"]
    lines: CitationLines | None = None  # markdown only
    page: int | None = None  # PDF only


class ThreadOpen(BaseModel):
    kind: Literal["thread"]
    question_id: int


class CitationResponse(BaseModel):
    rank: int
    resource_type: str
    label: str
    excerpt: str
    open: Annotated[
        ExternalOpen | AppFileOpen | ThreadOpen, Field(discriminator="kind")
    ]


class AttemptSummary(BaseModel):
    """Staff-only diagnostics for a question's AI attempt (§6.1)."""

    status: str
    error_code: str | None
    ingestion_profile: str | None
    embedding_model: str | None
    generation_model: str | None
    threshold_used: float | None
    top_similarity: float | None
    truncated: bool
    query_truncated: bool
    finished_at: datetime | None


class PostResponse(BaseModel):
    """A post. `author` is None exactly for AI posts (`author_role == "AI"`).

    The hide fields are staff-only: the serializer sets them only for
    effective staff, and the routes drop unset keys
    (`response_model_exclude_unset`), so other viewers never see them (§6.1).
    """

    id: int
    question_id: int
    author: AuthorSummary | None
    author_role: str
    kind: str
    body: str
    is_accepted: bool
    accepted_by: AuthorSummary | None
    accepted_at: datetime | None
    created_at: datetime
    citations: list[CitationResponse]
    # Staff only.
    is_hidden: bool | None = None
    hidden_by: AuthorSummary | None = None
    hidden_at: datetime | None = None


class PostAcceptPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    is_accepted: bool


class PostHidePatch(BaseModel):
    """Staff-only: hide or unhide an AI post from non-staff viewers (§6.10)."""

    model_config = ConfigDict(extra="forbid")
    is_hidden: bool


class QuestionDetail(BaseModel):
    id: int
    course_id: int
    title: str
    body: str
    status: str
    author: AuthorSummary
    categories: list[CategoryResponse]
    posts: list[PostResponse]
    closed_by: AuthorSummary | None
    closed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    # True while the AI attempt is pending or running; drives polling (§6.1).
    ai_pending: bool
    # Staff only; None when the question has no attempt row (§5).
    ai_attempt: AttemptSummary | None = None


# ---------------------------------------------------------------------------
# Course membership (for the app's course picker)
# ---------------------------------------------------------------------------


class MyCourseResponse(BaseModel):
    id: int
    name: str
    semester: str
    role: str
