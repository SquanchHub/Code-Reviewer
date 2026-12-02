"""
ChromaDB client, ingestion side (docs/design-rag.md §8.6, §18.1).

Uses `chromadb.AsyncHttpClient` only: the sync client would block the event
loop that live answers share (§6.9). The client has no per-request HTTP
timeout setting, so every call is bounded with `asyncio.timeout`. All failures
surface as ChromaError, which callers map to `chroma_error` (§6.5).

Collections are always created with cosine distance (§8.6, verified M6) and
with no embedding function: vectors always come from Infinity. The query side
(`query`, T5) only ever uses `get_collection`, never `get_or_create_collection`,
so retrieval can't create a collection as a side effect (§7).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import chromadb
from chromadb.api import AsyncClientAPI
from chromadb.config import Settings as ChromaSettings
from chromadb.errors import NotFoundError

from ....config import settings

MetadataValue = str | int | float | bool


class ChromaError(Exception):
    """Chroma unreachable, timed out, or returned an error."""


class CollectionNotFound(ChromaError):
    """The named collection does not exist."""


async def _client() -> AsyncClientAPI:
    url = urlsplit(settings.CHROMA_URL)
    return await chromadb.AsyncHttpClient(
        host=url.hostname or "chroma",
        port=url.port or 8000,
        ssl=url.scheme == "https",
        settings=ChromaSettings(anonymized_telemetry=False),
    )


async def _run(op: str, coro_factory, timeout: float):
    try:
        async with asyncio.timeout(timeout):
            client = await _client()
            return await coro_factory(client)
    except NotFoundError as exc:
        raise CollectionNotFound(f"{op}: collection not found") from exc
    except ChromaError:
        raise
    except Exception as exc:  # timeouts, connection errors, server errors
        raise ChromaError(f"{op} failed: {type(exc).__name__}") from exc


async def create_collection(name: str, *, timeout: float) -> None:
    """Create a new, empty cosine collection. Fails if `name` already exists."""

    async def op(client: AsyncClientAPI) -> None:
        await client.create_collection(
            name,
            configuration={"hnsw": {"space": "cosine"}},
            embedding_function=None,
        )

    await _run("create_collection", op, timeout)


async def add(
    name: str,
    *,
    ids: Sequence[str],
    embeddings: Sequence[Sequence[float]],
    documents: Sequence[str],
    metadatas: Sequence[Mapping[str, MetadataValue]],
    timeout: float,
) -> None:
    """Add entries to an existing collection (never creates one, §7)."""
    if not (len(ids) == len(embeddings) == len(documents) == len(metadatas)):
        raise ValueError("ids, embeddings, documents and metadatas differ in length")
    for meta in metadatas:
        # Chroma 1.5.9 rejects None values (M6): optional keys are omitted.
        if any(v is None for v in meta.values()):
            raise ValueError("chunk metadata must omit keys instead of using None")

    async def op(client: AsyncClientAPI) -> None:
        collection = await client.get_collection(name, embedding_function=None)
        await collection.add(
            ids=list(ids),
            embeddings=[list(e) for e in embeddings],
            documents=list(documents),
            metadatas=[dict(m) for m in metadatas],
        )

    await _run("add", op, timeout)


@dataclass(frozen=True)
class QueryHit:
    id: str
    distance: float  # cosine distance; similarity is 1 - distance (§7 step 3)
    document: str
    metadata: dict[str, Any]


async def query(
    name: str, embedding: Sequence[float], *, n_results: int, timeout: float
) -> list[QueryHit]:
    """The `n_results` nearest entries, nearest first. Read-only: a missing
    collection raises CollectionNotFound and is never created. An empty
    collection, or one with fewer entries, returns fewer hits."""

    async def op(client: AsyncClientAPI) -> list[QueryHit]:
        collection = await client.get_collection(name, embedding_function=None)
        result = await collection.query(
            query_embeddings=[list(embedding)],
            n_results=n_results,
            include=["documents", "metadatas", "distances"],
        )
        ids = result["ids"][0]
        return [
            QueryHit(id=str(i), distance=float(dist), document=doc, metadata=dict(meta))
            for i, dist, doc, meta in zip(
                ids,
                result["distances"][0],
                result["documents"][0],
                result["metadatas"][0],
                strict=True,
            )
        ]

    return await _run("query", op, timeout)


async def heartbeat(*, timeout: float) -> None:
    """Raises ChromaError unless the server answers its heartbeat."""

    async def op(client: AsyncClientAPI) -> None:
        await client.heartbeat()

    await _run("heartbeat", op, timeout)


async def count(name: str, *, timeout: float) -> int:
    async def op(client: AsyncClientAPI) -> int:
        collection = await client.get_collection(name, embedding_function=None)
        return await collection.count()

    return await _run("count", op, timeout)


async def drop_collection(name: str, *, timeout: float) -> bool:
    """Delete a collection. Returns False if it was already gone (idempotent)."""

    async def op(client: AsyncClientAPI) -> None:
        await client.delete_collection(name)

    try:
        await _run("drop_collection", op, timeout)
    except CollectionNotFound:
        return False
    return True


async def list_collection_names(prefix: str, *, timeout: float) -> list[str]:
    """Names of all collections starting with `prefix` (for garbage collection)."""

    async def op(client: AsyncClientAPI) -> list[str]:
        names: list[str] = []
        offset, page = 0, 100
        while True:
            batch = await client.list_collections(limit=page, offset=offset)
            names.extend(c.name for c in batch)
            if len(batch) < page:
                return [n for n in names if n.startswith(prefix)]
            offset += page

    return await _run("list_collections", op, timeout)
