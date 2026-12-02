"""
Live round trip through the Infinity and Chroma client wrappers
(docs/design-rag.md §11, §8.6).

The RAG services publish no host ports (§11), so the check runs *inside* the
backend container: the script below is piped to `docker compose exec backend
python -`, which uses the backend's own settings and network. It needs the
infinity and chroma services running and healthy.

Run with:
    cd tests/integration && pytest test_rag_clients.py -v
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import uuid

from .availability import MINILM, require_chroma, require_compose_service, require_embedding_model

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent

_SCRIPT = """
import asyncio, json, math
from app.config import settings
from app.services.rag.clients import chroma, infinity

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
NAME = "{name}"

async def main():
    out = {{}}
    out["models"] = await infinity.list_models(timeout=10)
    vecs = await infinity.embed(MODEL, ["late policy slip days", "project 2 due date"], timeout=30)
    out["dims"] = [len(v) for v in vecs]
    out["norm"] = round(math.sqrt(sum(x * x for x in vecs[0])), 3)

    await chroma.create_collection(NAME, timeout=10)
    try:
        await chroma.create_collection(NAME, timeout=10)
        out["duplicate_create"] = "allowed"
    except chroma.ChromaError as exc:
        out["duplicate_create"] = type(exc).__name__
    await chroma.add(
        NAME,
        ids=["a", "b"],
        embeddings=vecs,
        documents=["late policy slip days", "project 2 due date"],
        metadatas=[{{"resource_type": "syllabus", "chunk_index": 0}}, {{"page": 2}}],
        timeout=10,
    )
    out["count"] = await chroma.count(NAME, timeout=10)
    out["listed"] = NAME in await chroma.list_collection_names("qna_", timeout=10)
    out["dropped"] = await chroma.drop_collection(NAME, timeout=10)
    out["dropped_again"] = await chroma.drop_collection(NAME, timeout=10)
    try:
        await chroma.count(NAME, timeout=10)
        out["count_after_drop"] = "found"
    except chroma.CollectionNotFound:
        out["count_after_drop"] = "CollectionNotFound"
    print(json.dumps(out))

asyncio.run(main())
"""


def _run_in_backend(script: str) -> dict:
    require_compose_service("backend", "run the client script inside it")
    proc = subprocess.run(
        ["docker", "compose", "exec", "-T", "backend", "python", "-"],
        input=script,
        capture_output=True,
        text=True,
        cwd=_REPO_ROOT,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_infinity_and_chroma_round_trip(docker_stack, base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    require_chroma(base_url, course_id, staff_token)
    name = f"qna_test_{uuid.uuid4().hex[:12]}"
    out = _run_in_backend(_SCRIPT.format(name=name))

    assert "sentence-transformers/all-MiniLM-L6-v2" in out["models"]
    assert out["dims"] == [384, 384]
    assert out["norm"] == 1.0
    assert out["duplicate_create"] == "ChromaError"
    assert out["count"] == 2
    assert out["listed"] is True
    assert out["dropped"] is True
    assert out["dropped_again"] is False
    assert out["count_after_drop"] == "CollectionNotFound"
