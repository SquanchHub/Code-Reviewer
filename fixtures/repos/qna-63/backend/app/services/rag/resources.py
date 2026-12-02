"""
RAG resources and snapshots (docs/design-rag.md §8.1).

A fetch, clone or upload produces an immutable snapshot (`rag_snapshots` plus
its `rag_files`), which becomes the resource's current snapshot. Snapshots are
never deleted: posted citations may point to them. Callers commit.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ...common.exceptions import ConflictError, NotFoundError
from ...models.rag import RagFile, RagResource, RagSnapshot
from .fetch import fetch_page
from .uploads import StoredFile

logger = structlog.get_logger()


@dataclass(frozen=True)
class SnapshotContent:
    """What a fetch, clone or upload produced, ready to store."""

    files: tuple[StoredFile, ...]
    source_ref: str
    skipped: dict[str, int] = field(default_factory=dict)


async def get_resource(
    db: AsyncSession, course_id: int, resource_id: int
) -> RagResource:
    """The resource, scoped to the course: another course's id is 404."""
    resource = await db.get(RagResource, resource_id)
    if resource is None or resource.course_id != course_id:
        raise NotFoundError("Resource not found")
    return resource


async def create_resource(
    db: AsyncSession,
    *,
    course_id: int,
    user_id: str,
    type_: str,
    origin: str,
    display_name: str,
    url: str | None = None,
    project_path: str | None = None,
) -> RagResource:
    resource = RagResource(
        course_id=course_id,
        type=type_,
        origin=origin,
        url=url,
        project_path=project_path,
        display_name=display_name,
        created_by_user_id=user_id,
    )
    db.add(resource)
    await db.flush()
    # Load server defaults (created_at) and unset columns now: an async
    # session can't lazy-load them later.
    await db.refresh(resource)
    return resource


async def add_snapshot(
    db: AsyncSession, resource: RagResource, content: SnapshotContent
) -> RagSnapshot:
    """Store a new snapshot with its files and make it current."""
    snapshot = RagSnapshot(
        resource_id=resource.id,
        source_ref=content.source_ref,
        fetched_at=datetime.now(timezone.utc),
        file_count=len(content.files),
        total_bytes=sum(f.size for f in content.files),
        skipped=dict(content.skipped),
    )
    db.add(snapshot)
    await db.flush()
    db.add_all(
        RagFile(
            snapshot_id=snapshot.id,
            path=f.path,
            content_type=f.content_type,
            sha256=f.sha256,
            size=f.size,
            content=f.data,
        )
        for f in content.files
    )
    resource.current_snapshot_id = snapshot.id
    await db.flush()
    logger.info(
        "rag_snapshot_created",
        resource_id=resource.id,
        snapshot_id=snapshot.id,
        origin=resource.origin,
        file_count=snapshot.file_count,
        total_bytes=snapshot.total_bytes,
        skipped=snapshot.skipped,
    )
    return snapshot


async def set_archived(db: AsyncSession, resource: RagResource, archived: bool) -> None:
    if archived == (resource.archived_at is not None):
        raise ConflictError(
            "Resource is already archived" if archived else "Resource is not archived"
        )
    resource.archived_at = datetime.now(timezone.utc) if archived else None
    await db.flush()


async def list_resources(db: AsyncSession, course_id: int) -> list[RagResource]:
    result = await db.execute(
        select(RagResource)
        .where(RagResource.course_id == course_id)
        .order_by(RagResource.id)
    )
    return list(result.scalars())


async def serialize_resources(
    db: AsyncSession, resources: Iterable[RagResource]
) -> list[dict[str, Any]]:
    """Resources with their current snapshot and its file list (never the
    file contents, which are only selected by the viewer and ingestion)."""
    resources = list(resources)
    snapshot_ids = [r.current_snapshot_id for r in resources if r.current_snapshot_id]
    snapshots: dict[int, RagSnapshot] = {}
    files: dict[int, list[dict[str, Any]]] = {i: [] for i in snapshot_ids}
    if snapshot_ids:
        for s in (
            await db.execute(
                select(RagSnapshot).where(RagSnapshot.id.in_(snapshot_ids))
            )
        ).scalars():
            snapshots[s.id] = s
        rows = await db.execute(
            select(
                RagFile.snapshot_id,
                RagFile.path,
                RagFile.content_type,
                RagFile.size,
                RagFile.sha256,
            )
            .where(RagFile.snapshot_id.in_(snapshot_ids))
            .order_by(RagFile.snapshot_id, RagFile.path)
        )
        for snapshot_id, path, content_type, size, sha256 in rows:
            files[snapshot_id].append(
                {
                    "path": path,
                    "content_type": content_type,
                    "size": size,
                    "sha256": sha256,
                }
            )

    out = []
    for r in resources:
        s = snapshots.get(r.current_snapshot_id) if r.current_snapshot_id else None
        out.append(
            {
                "id": r.id,
                "type": r.type,
                "origin": r.origin,
                "url": r.url,
                "project_path": r.project_path,
                "display_name": r.display_name,
                "archived_at": r.archived_at,
                "created_at": r.created_at,
                "current_snapshot": None
                if s is None
                else {
                    "id": s.id,
                    "source_ref": s.source_ref,
                    "fetched_at": s.fetched_at,
                    "file_count": s.file_count,
                    "total_bytes": s.total_bytes,
                    "skipped": s.skipped,
                    "files": files[s.id],
                },
            }
        )
    return out


# ---------------------------------------------------------------------------
# URL-origin web pages (§8.2)
# ---------------------------------------------------------------------------

# A fetched page is stored as one file under this name. It's never a
# citation target itself: URL-origin pages are cited by their URL (§9.2).
FETCHED_PAGE_PATH = "page.html"


def _page_content_type(header: str) -> str:
    """`text/html`, plus the server's charset if it declared one, so the page
    can later be decoded as the server meant it."""
    params = [p.strip() for p in header.split(";")[1:]]
    charset = next((p for p in params if p.lower().startswith("charset=")), None)
    return ("text/html; " + charset.lower())[:100] if charset else "text/html"


async def fetch_web_snapshot(url: str) -> SnapshotContent:
    page = await fetch_page(url)
    file = StoredFile(
        FETCHED_PAGE_PATH, _page_content_type(page.content_type), page.data
    )
    return SnapshotContent((file,), file.sha256)
