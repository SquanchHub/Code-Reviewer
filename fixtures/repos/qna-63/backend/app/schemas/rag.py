from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# RAG resources (docs/design-rag.md §8.1, §13)
# ---------------------------------------------------------------------------


class RagResourceCreate(BaseModel):
    """Register a URL resource and fetch (web page) or clone (repository) its
    first snapshot."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["syllabus", "schedule", "repository"]
    url: str = Field(..., min_length=1, max_length=2048)
    display_name: str = Field(..., min_length=1, max_length=255)


# ---------------------------------------------------------------------------
# Ingestion profiles (§8.6)
# ---------------------------------------------------------------------------


class ChunkingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Semantic chunking is optional and not planned (§8.5).
    method: Literal["sliding"]
    size: int
    overlap: int


class ProfileChunking(BaseModel):
    """All four keys are required; historical Q&A is always atomic."""

    model_config = ConfigDict(extra="forbid")

    syllabus: ChunkingSpec
    schedule: ChunkingSpec
    repo_markdown: ChunkingSpec
    repo_pdf: ChunkingSpec


class ProfileCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., pattern=r"^[a-z0-9][a-z0-9-]{1,48}$")
    embedding_model: str = Field(..., min_length=1, max_length=255)
    chunking: ProfileChunking
    # Default to the model registry's values when omitted.
    query_instruction: str | None = Field(None, max_length=2000)
    document_prefix: str | None = Field(None, max_length=2000)
    default_threshold: float | None = Field(None, ge=0, le=1)


class ProfileUpdate(BaseModel):
    """default_threshold is the one mutable profile field (§8.6)."""

    model_config = ConfigDict(extra="forbid")

    default_threshold: float = Field(..., ge=0, le=1)


class ResyncRequest(BaseModel):
    """Re-ingest into this profile after the new snapshot; default: the
    course's active profile (§8.1)."""

    model_config = ConfigDict(extra="forbid")

    profile: str | None = Field(None, min_length=1, max_length=50)


class StaffFileTicketRequest(BaseModel):
    """Staff Resources page: open any snapshot's file (design-rag.md §9.4)."""

    model_config = ConfigDict(extra="forbid")
    snapshot_id: int
    path: str = Field(..., min_length=1, max_length=1024)
    view: Literal["text", "lines", "pdf", "original"]


# ---------------------------------------------------------------------------
# POST /rag/compare (T6 fixed contract, design-rag.md §10)
# ---------------------------------------------------------------------------


class CompareRequest(BaseModel):
    """Every field applies to this request only; live defaults never change."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=10_000)
    ingestion_profile: str = Field(..., min_length=1, max_length=50)
    # Strict: a JSON number, not a numeric string or a boolean.
    similarity_threshold: float = Field(
        ..., ge=0, le=1, strict=True, allow_inf_nan=False
    )
    # The literal system message for this call, not a label (§7.1).
    system_prompt: str = Field(..., min_length=1, max_length=10_000)
    # An Ollama tag that must already be pulled; never a fallback (§7.2).
    generation_model: str = Field(..., min_length=1, max_length=255)


# The response models carry exactly the contract's keys: diagnostics such as
# run_id or limiter_wait_ms go to the logs, never here (§10).


class CompareChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_type: str
    source_url: str
    similarity_score: float
    text: str


class CompareMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    embedding_time_ms: int
    retrieval_time_ms: int
    generation_time_ms: int
    cpu_percent: float


class CompareResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    matched: bool
    retrieved_chunks: list[CompareChunk]
    answer: str | None
    metrics: CompareMetrics
