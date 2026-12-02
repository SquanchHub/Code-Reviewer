"""
Integration tests for ingestion profiles (docs/design-rag.md §8.6, §13;
§16: profile creation with a model Infinity doesn't serve → 422; PATCH can
change default_threshold and nothing else).

Run with:
    cd tests/integration && pytest test_rag_profiles.py -v
"""

from __future__ import annotations

import json
import pathlib
import subprocess

import httpx
import pytest

from .availability import require_compose_service, require_embedding_model

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
GTE = "Alibaba-NLP/gte-Qwen2-1.5B-instruct"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def chunking(size=254, overlap=32, **override):
    spec = {t: {"method": "sliding", "size": size, "overlap": overlap}
            for t in ("syllabus", "schedule", "repo_markdown", "repo_pdf")}
    spec.update(override)
    return spec


def create_profile(base_url, course_id, token, name="sliding-window", model=MINILM, **extra):
    body = {"name": name, "embedding_model": model, "chunking": chunking(), **extra}
    return httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles", json=body,
                      headers=_h(token), timeout=20.0)


def test_create_with_registry_defaults(base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    r = create_profile(base_url, course_id, staff_token)
    assert r.status_code == 201, r.text
    p = r.json()
    assert {k: p[k] for k in ("name", "embedding_model", "query_instruction", "document_prefix",
                              "default_threshold", "ready", "active", "active_run")} == {
        "name": "sliding-window", "embedding_model": MINILM, "query_instruction": "",
        "document_prefix": "", "default_threshold": 0.4, "ready": False, "active": False,
        "active_run": None,
    }
    assert p["chunking"] == chunking()
    listed = httpx.get(f"{base_url}/api/courses/{course_id}/rag/profiles",
                       headers=_h(staff_token), timeout=10.0).json()
    assert [x["name"] for x in listed] == ["sliding-window"]


def test_explicit_values_override_the_defaults(base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    r = create_profile(base_url, course_id, staff_token, name="tailored",
                       query_instruction="query: ", document_prefix="passage: ",
                       default_threshold=0.75)
    assert r.status_code == 201, r.text
    p = r.json()
    assert (p["query_instruction"], p["document_prefix"], p["default_threshold"]) == (
        "query: ", "passage: ", 0.75)


def test_duplicate_names_are_409(base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    assert create_profile(base_url, course_id, staff_token).status_code == 201
    r = create_profile(base_url, course_id, staff_token)
    assert r.status_code == 409


@pytest.mark.parametrize("name", ["Sliding", "-x", "a", "x" * 50, "has space", "under_score"])
def test_bad_names_are_422(base_url, course_id, staff_token, name):
    assert create_profile(base_url, course_id, staff_token, name=name).status_code == 422


def test_unknown_model_is_422(base_url, course_id, staff_token):
    r = create_profile(base_url, course_id, staff_token, model="BAAI/bge-small-en-v1.5")
    assert r.status_code == 422 and r.json()["error"] == "UNKNOWN_MODEL"


def _served_models() -> list[str]:
    """Asked of Infinity itself (it has no host port), not inferred from
    the route under test."""
    script = (
        "import asyncio, json\n"
        "from app.services.rag.clients import infinity\n"
        "print(json.dumps(asyncio.run(infinity.list_models(timeout=10))))\n"
    )
    require_compose_service("backend", "ask Infinity, which has no host port, from inside it")
    out = subprocess.run(["docker", "compose", "exec", "-T", "backend", "python", "-"],
                         input=script, capture_output=True, text=True, cwd=_REPO_ROOT, timeout=60)
    assert out.returncode == 0, out.stderr[-1000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_model_infinity_does_not_serve_is_422(base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    if GTE in _served_models():
        pytest.skip("this Infinity serves gte-Qwen2")
    r = create_profile(base_url, course_id, staff_token, name="embedding-alt", model=GTE)
    assert r.status_code == 422 and r.json()["error"] == "MODEL_NOT_SERVED"


@pytest.mark.parametrize(
    "spec",
    [
        chunking(size=255),  # over MiniLM's 254 content tokens
        chunking(size=32, overlap=32),
        chunking(size=0, overlap=0),
        chunking(overlap=-1),
    ],
)
def test_chunk_sizes_outside_the_model_limit_are_422(base_url, course_id, staff_token, spec):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles",
                   json={"name": "p1", "embedding_model": MINILM, "chunking": spec},
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 422 and r.json()["error"] == "BAD_CHUNKING", r.text


@pytest.mark.parametrize(
    "spec",
    [
        {k: v for k, v in chunking().items() if k != "repo_pdf"},
        chunking(repo_pdf={"method": "semantic", "size": 128, "overlap": 16}),
        {**chunking(), "historical_qa": {"method": "sliding", "size": 10, "overlap": 1}},
        chunking(syllabus={"method": "sliding", "size": 100}),
    ],
)
def test_chunking_schema_is_strict(base_url, course_id, staff_token, spec):
    # With Infinity down, the `semantic` case fails on the served-model check
    # before its chunking is validated.
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles",
                   json={"name": "p1", "embedding_model": MINILM, "chunking": spec},
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 422 and r.json()["error"] == "VALIDATION_ERROR"


def test_patch_changes_default_threshold_only(base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    create_profile(base_url, course_id, staff_token)
    url = f"{base_url}/api/courses/{course_id}/rag/profiles/sliding-window"
    r = httpx.patch(url, json={"default_threshold": 0.42}, headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 200 and r.json()["default_threshold"] == 0.42
    for body in ({"embedding_model": MINILM}, {"default_threshold": 0.5, "name": "x"},
                 {"chunking": chunking()}, {"default_threshold": 1.5}, {}):
        r = httpx.patch(url, json=body, headers=_h(staff_token), timeout=10.0)
        assert r.status_code == 422, body
    r = httpx.patch(f"{url}-missing", json={"default_threshold": 0.5},
                    headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 404


def test_activating_a_profile_that_is_not_ready_is_409(base_url, course_id, staff_token):
    require_embedding_model(base_url, course_id, staff_token, MINILM)
    create_profile(base_url, course_id, staff_token)
    base = f"{base_url}/api/courses/{course_id}/rag/profiles"
    r = httpx.post(f"{base}/sliding-window/activate", headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 409
    r = httpx.post(f"{base}/nope/activate", headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 404
