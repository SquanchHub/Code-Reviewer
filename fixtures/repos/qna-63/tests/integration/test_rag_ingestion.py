"""
Integration tests for ingestion runs, staged collections and retention
(docs/design-rag.md §8.6, §9.1; §16 ingestion cases).

Runs use the live Infinity (MiniLM) and Chroma. Chroma has no host port, so
collection contents are read by a script piped to the backend container.

Run with:
    cd tests/integration && pytest test_rag_ingestion.py -v
"""

from __future__ import annotations

import io
import json
import pathlib
import subprocess
import time
import zipfile

import httpx
import pytest

from .availability import require_chroma, require_compose_service, require_embedding_model
from .conftest import admin_headers, login_as_netid

_ROOT = pathlib.Path(__file__).parents[2]
MINILM = "sentence-transformers/all-MiniLM-L6-v2"
EMPTY_QA = "0:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _h(token):
    return {"Authorization": f"Bearer {token}"}


def _zip_tree(*rel: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for r in rel:
            p = _ROOT / r
            for f in sorted(p.rglob("*")) if p.is_dir() else [p]:
                if f.is_file():
                    z.writestr(str(f.relative_to(_ROOT)), f.read_bytes())
    return buf.getvalue()


def _upload(base_url, course_id, token, rtype, name, data, filename):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/upload",
                   data={"type": rtype, "display_name": name},
                   files=[("file", (filename, data, "application/octet-stream"))],
                   headers=_h(token), timeout=30.0)
    assert r.status_code == 201, r.text
    return r.json()


def _chunking(size=254, overlap=32):
    return {t: {"method": "sliding", "size": size, "overlap": overlap}
            for t in ("syllabus", "schedule", "repo_markdown", "repo_pdf")}


def _profile(base_url, course_id, token, name, **extra):
    # Creating a profile checks that Infinity serves its model, and every
    # caller goes on to ingest into Chroma.
    require_embedding_model(base_url, course_id, token, MINILM)
    require_chroma(base_url, course_id, token)
    body = {"name": name, "embedding_model": MINILM, "chunking": _chunking(), **extra}
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles", json=body,
                   headers=_h(token), timeout=20.0)
    assert r.status_code == 201, r.text


def _ingest(base_url, course_id, token, name):
    return httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles/{name}/ingest",
                      headers=_h(token), timeout=20.0)


def _wait(base_url, course_id, token, run_id, timeout=240):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = httpx.get(f"{base_url}/api/courses/{course_id}/rag/runs/{run_id}",
                      headers=_h(token), timeout=10.0)
        assert r.status_code == 200, r.text
        if r.json()["status"] in ("succeeded", "failed"):
            return r.json()
        time.sleep(0.5)
    raise AssertionError(f"run {run_id} did not finish in {timeout}s")


def _run_to_end(base_url, course_id, token, name):
    r = _ingest(base_url, course_id, token, name)
    assert r.status_code == 202, r.text
    assert r.json()["status"] == "pending"
    return _wait(base_url, course_id, token, r.json()["id"])


def _profiles(base_url, course_id, token):
    r = httpx.get(f"{base_url}/api/courses/{course_id}/rag/profiles", headers=_h(token), timeout=10.0)
    return {p["name"]: p for p in r.json()}


_READ_SCRIPT = """
import asyncio, json
from app.services.rag.clients import chroma
from app.services.rag.citations import build_citation

async def main():
    names = await chroma.list_collection_names("qna_", timeout=10)
    out = {{"exists": {{n: n in names for n in {names!r}}}}}
    if {read!r} in names:
        client = await chroma._client()
        col = await client.get_collection({read!r}, embedding_function=None)
        got = await col.get(include=["metadatas", "documents"])
        out["metadatas"] = got["metadatas"]
        out["documents"] = got["documents"]
        out["citations"] = [build_citation(m) for m in got["metadatas"]]
    print(json.dumps(out))

asyncio.run(main())
"""


def _chroma(names: list[str], read: str | None = None) -> dict:
    require_compose_service("backend", "read Chroma, which has no host port, from inside it")
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "backend", "python", "-"],
        input=_READ_SCRIPT.format(names=names, read=read),
        capture_output=True, text=True, cwd=_ROOT, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# The eval content, end to end (§16 evaluation procedure steps 2–6)
# ---------------------------------------------------------------------------


def test_ingest_the_eval_content_and_read_it_back(base_url, course_id, staff_token):
    resources = [
        _upload(base_url, course_id, staff_token, "syllabus", "Syllabus",
                _zip_tree("eval/sample_data/web/syllabus.html"), "eval-syllabus.zip"),
        _upload(base_url, course_id, staff_token, "schedule", "Schedule",
                _zip_tree("eval/sample_data/web/schedule.html"), "eval-schedule.zip"),
        _upload(base_url, course_id, staff_token, "repository", "Repo",
                _zip_tree("eval/sample_data/repo"), "eval-repo.zip"),
    ]
    _profile(base_url, course_id, staff_token, "sliding-window")
    run = _run_to_end(base_url, course_id, staff_token, "sliding-window")
    assert run["status"] == "succeeded", run
    assert run["collection_name"] == f"qna_p{run['collection_name'].split('_p')[1].split('_r')[0]}_r{run['id']}"
    assert run["source_refs"] == {
        **{str(r["id"]): r["current_snapshot"]["source_ref"] for r in resources},
        "historical_qa": EMPTY_QA,
    }
    counts = run["counts"]
    for t in ("syllabus", "schedule", "repo_markdown", "repo_pdf"):
        assert counts[t] > 0, counts
    assert counts["historical_qa"] == 0

    profile = _profiles(base_url, course_id, staff_token)["sliding-window"]
    assert profile["ready"] and profile["active_run"]["id"] == run["id"]
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/profiles/sliding-window/activate",
                   headers=_h(staff_token), timeout=10.0)
    assert r.status_code == 200 and r.json()["active"] is True

    data = _chroma([run["collection_name"]], read=run["collection_name"])
    metas = data["metadatas"]
    assert len(metas) == counts["entries"]
    common = {"course_id", "profile_id", "run_id", "resource_id", "resource_type", "origin",
              "source_url", "source_ref", "snapshot_id", "file_path", "section_path",
              "chunk_index", "content_sha256"}
    per_type = {
        "syllabus": {"vis_start", "vis_end"},
        "schedule": {"vis_start", "vis_end"},
        "repo_markdown": {"line_start", "line_end"},
        "repo_pdf": {"page"},
    }
    fallbacks = 0
    for meta, doc, cite in zip(metas, data["documents"], data["citations"]):
        assert None not in meta.values()
        rtype = meta["resource_type"]
        optional = {"frag_start", "frag_end"} if rtype in ("syllabus", "schedule") else set()
        assert common | per_type[rtype] <= set(meta) <= common | per_type[rtype] | optional, meta
        if rtype in ("syllabus", "schedule") and "frag_start" not in meta:
            fallbacks += 1
        assert meta["run_id"] == run["id"] and meta["course_id"] == course_id
        assert meta["file_path"] in cite["source_url"]
        assert meta["file_path"].startswith("eval/sample_data/")
        assert cite["target_kind"] == "app_file"
        assert doc  # stored text, never empty
    assert fallbacks == counts["fragment_fallbacks"]


# ---------------------------------------------------------------------------
# Staged collections, failure, retention (§8.6)
# ---------------------------------------------------------------------------


def _small_course(base_url, course_id, token, html=b"<h1>Late policy</h1><p>Five slip days.</p>"):
    return _upload(base_url, course_id, token, "syllabus", "S", html, "s.html")


def test_each_profile_and_run_gets_its_own_collection(base_url, course_id, staff_token):
    _small_course(base_url, course_id, staff_token)
    _profile(base_url, course_id, staff_token, "first")
    _profile(base_url, course_id, staff_token, "second")
    a = _run_to_end(base_url, course_id, staff_token, "first")
    b = _run_to_end(base_url, course_id, staff_token, "second")
    assert a["status"] == b["status"] == "succeeded"
    assert a["collection_name"] != b["collection_name"]
    c = _run_to_end(base_url, course_id, staff_token, "first")
    assert c["status"] == "succeeded"
    first = _profiles(base_url, course_id, staff_token)["first"]
    assert first["active_run"]["id"] == c["id"]
    old = httpx.get(f"{base_url}/api/courses/{course_id}/rag/runs/{a['id']}",
                    headers=_h(staff_token), timeout=10.0).json()
    assert old["retired_at"] is not None
    # Another run triggers garbage collection (§8.6), which must keep the
    # retired collection for RAG_RETENTION_S.
    d = _run_to_end(base_url, course_id, staff_token, "second")
    assert d["status"] == "succeeded"
    exists = _chroma([a["collection_name"], c["collection_name"], d["collection_name"]])["exists"]
    assert all(exists.values())


def test_retired_collection_cap_is_409(base_url, course_id, staff_token):
    _small_course(base_url, course_id, staff_token)
    _profile(base_url, course_id, staff_token, "capped")
    for _ in range(3):  # 1 active + 2 retired inside the retention window
        assert _run_to_end(base_url, course_id, staff_token, "capped")["status"] == "succeeded"
    r = _ingest(base_url, course_id, staff_token, "capped")
    assert r.status_code == 409 and r.json()["error"] == "RETIRED_CAP"


def test_a_failed_run_leaves_the_previous_version_active(base_url, course_id, staff_token):
    """A long document_prefix leaves room for only a few tokens per chunk, so
    a tiny page ingests and a longer one fails the fit check (§8.5)."""
    resource = _upload(base_url, course_id, staff_token, "syllabus", "S", b"<p>Hi.</p>", "s.html")
    prefix = "passage " * 245
    _profile(base_url, course_id, staff_token, "fragile", document_prefix=prefix)
    good = _run_to_end(base_url, course_id, staff_token, "fragile")
    assert good["status"] == "succeeded", good

    long_page = b"<p>" + b" ".join(b"word%d" % i for i in range(200)) + b"</p>"
    r = httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{resource['id']}/upload",
                   files=[("file", ("s.html", long_page, "text/html"))],
                   headers=_h(staff_token), timeout=30.0)
    assert r.status_code == 201, r.text
    bad = _run_to_end(base_url, course_id, staff_token, "fragile")
    assert (bad["status"], bad["error_code"]) == ("failed", "chunk_too_long")
    assert bad["collection_name"] is None  # the staging collection was dropped
    profile = _profiles(base_url, course_id, staff_token)["fragile"]
    assert profile["active_run"]["id"] == good["id"]
    exists = _chroma([good["collection_name"], f"qna_p{good['collection_name'].split('_p')[1].split('_r')[0]}_r{bad['id']}"])["exists"]
    assert list(exists.values()) == [True, False]


def test_a_second_run_for_a_busy_profile_is_409(base_url, course_id, staff_token):
    _upload(base_url, course_id, staff_token, "repository", "Repo",
            _zip_tree("eval/sample_data/repo"), "eval-repo.zip")
    _profile(base_url, course_id, staff_token, "busy")
    first = _ingest(base_url, course_id, staff_token, "busy")
    assert first.status_code == 202
    second = _ingest(base_url, course_id, staff_token, "busy")
    assert second.status_code == 409 and second.json()["error"] == "RUN_ACTIVE"
    assert _wait(base_url, course_id, staff_token, first.json()["id"])["status"] == "succeeded"


def test_archived_resources_are_left_out(base_url, course_id, staff_token):
    keep = _small_course(base_url, course_id, staff_token)
    gone = _upload(base_url, course_id, staff_token, "schedule", "Old", b"<p>Week 1</p>", "o.html")
    httpx.post(f"{base_url}/api/courses/{course_id}/rag/resources/{gone['id']}/archive",
               headers=_h(staff_token), timeout=10.0)
    _profile(base_url, course_id, staff_token, "arch")
    run = _run_to_end(base_url, course_id, staff_token, "arch")
    assert set(run["source_refs"]) == {str(keep["id"]), "historical_qa"}
    assert run["counts"].get("schedule", 0) == 0


def test_historical_pairs_are_ingested(base_url, course_id, staff_token, student_token, category_id):
    r = httpx.post(f"{base_url}/api/courses/{course_id}/questions",
                   json={"title": "When is P3 due?", "body": "Asking for the date.",
                         "category_ids": [category_id]}, headers=_h(student_token), timeout=10.0)
    qid = r.json()["id"]
    httpx.post(f"{base_url}/api/courses/{course_id}/questions/{qid}/posts",
               json={"kind": "ANSWER", "body": "October 27."}, headers=_h(staff_token), timeout=10.0)
    httpx.post(f"{base_url}/api/courses/{course_id}/questions/{qid}/close",
               headers=_h(staff_token), timeout=10.0)
    _profile(base_url, course_id, staff_token, "qa")
    run = _run_to_end(base_url, course_id, staff_token, "qa")
    assert run["status"] == "succeeded" and run["counts"]["historical_qa"] == 1
    assert run["source_refs"]["historical_qa"].startswith("1:")
    data = _chroma([run["collection_name"]], read=run["collection_name"])
    [meta] = data["metadatas"]
    assert (meta["resource_type"], meta["question_id"], meta["pair_id"]) == ("historical_qa", qid, f"qa-{qid}")
    assert data["documents"] == ["Q: When is P3 due?\n\nAsking for the date.\n\nA: October 27."]
    assert data["citations"][0]["target_kind"] == "thread"


def test_runs_are_course_scoped(base_url, admin_token, course_id, staff_token):
    _small_course(base_url, course_id, staff_token)
    _profile(base_url, course_id, staff_token, "scoped")
    run = _run_to_end(base_url, course_id, staff_token, "scoped")
    other = httpx.post(f"{base_url}/api/admin/courses", json={"name": "Other", "semester": "T"},
                       headers=admin_headers(admin_token), timeout=10.0).json()["id"]
    other_staff = login_as_netid(base_url, admin_token, other, "STAFF")
    r = httpx.get(f"{base_url}/api/courses/{other}/rag/runs/{run['id']}", headers=_h(other_staff), timeout=10.0)
    assert r.status_code == 404
    r = _ingest(base_url, course_id, staff_token, "missing")
    assert r.status_code == 404
