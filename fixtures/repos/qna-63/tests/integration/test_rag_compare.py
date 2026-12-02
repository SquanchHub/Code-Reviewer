"""
POST …/rag/compare against real models, with disposable data
(docs/design-rag.md §10, §16 "Compare").

The stack is the one test_rag_live_e2e.py uses: its own MySQL, Redis, Chroma
and backend, borrowing only the stateless dev `infinity` and `ollama`
containers, which are detached afterwards. The dev database and dev Chroma are
never touched.

The eval syllabus and schedule are ingested into a disposable course under a
`sliding-window` MiniLM profile. Its live `default_threshold` is then set to
0.99 so that a compare call matching at the request's 0.40 proves the request
value, not the profile default, was used.

Every MySQL table and every Chroma collection is fingerprinted after setup and
again after the compare calls: compare must not create, change or delete
anything (§10 "Dry run").

Needs the dev stack's `infinity` and `ollama` running with qwen2.5:1.5b
pulled; the generation-model test also needs qwen2.5:3b.

Run with:
    cd tests/integration && pytest test_rag_compare.py -v
"""

from __future__ import annotations

import json
import re
import subprocess
import uuid

import httpx
import pytest

from .availability import require_pulled_in_container
from .conftest import admin_headers, login_as_netid
from .test_rag_ai_posts_http import _admin_credentials
from .test_rag_ingestion import _profile, _run_to_end, _upload, _zip_tree
from .test_rag_live_e2e import stack  # noqa: F401  (module-scoped fixture)

BASELINE = {
    "ingestion_profile": "sliding-window",
    "similarity_threshold": 0.40,
    "system_prompt": (
        "Only use the information provided in the tagged context to answer questions. "
        "If the context does not contain enough information to answer, say so rather than guessing."
    ),
    "generation_model": "qwen2.5:1.5b",
}
IN_SCOPE = "How many slip days does each student get?"
OUT_OF_SCOPE = "What's the best pizza topping?"
SYLLABUS_PATH = "eval/sample_data/web/syllabus.html"
UNPULLED = "qwen2.5:0.5b"  # a real tag, never pulled by ollama-init
TOP_KEYS = {"matched", "retrieved_chunks", "answer", "metrics"}
CHUNK_KEYS = {"resource_type", "source_url", "similarity_score", "text"}
METRIC_KEYS = {"embedding_time_ms", "retrieval_time_ms", "generation_time_ms", "cpu_percent"}
RAG_TOP_K = 5


def _h(token, **extra):
    return {"Authorization": f"Bearer {token}", **extra}


def _pulled(ollama_container: str) -> set[str]:
    out = subprocess.run(["docker", "exec", ollama_container, "ollama", "list"],
                         capture_output=True, text=True, check=True).stdout  # fmt: skip
    return {line.split()[0] for line in out.splitlines()[1:] if line.strip()}


_CHROMA_SCRIPT = """
import asyncio, json
from app.services.rag.clients import chroma

async def main():
    names = sorted(await chroma.list_collection_names("", timeout=10))
    print(json.dumps({n: await chroma.count(n, timeout=10) for n in names}))

asyncio.run(main())
"""


def _fingerprint(w) -> dict:
    """Every table's checksum and next AUTO_INCREMENT, and every Chroma
    collection with its document count."""
    db = w["db"]
    tables = sorted(db.sql("SHOW TABLES").stdout.split())
    checksums = db.sql(f"CHECKSUM TABLE {', '.join(f'`{t}`' for t in tables)}").stdout
    autoinc = db.sql(
        "SET SESSION information_schema_stats_expiry = 0; "
        "SELECT TABLE_NAME, AUTO_INCREMENT FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA = 'qna' ORDER BY TABLE_NAME"
    ).stdout
    chroma = subprocess.run(["docker", "exec", "-i", db.backend, "python", "-"], input=_CHROMA_SCRIPT,
                            capture_output=True, text=True, check=True).stdout  # fmt: skip
    return {"checksums": checksums, "autoinc": autoinc, "chroma": json.loads(chroma)}


@pytest.fixture(scope="module")
def world(stack):  # noqa: F811
    base = stack["base"]
    username, password = _admin_credentials()
    admin = httpx.post(f"{base}/api/auth/login", json={"username": username, "password": password},
                       timeout=10).json()["access_token"]  # fmt: skip

    def course():
        r = httpx.post(f"{base}/api/admin/courses", headers=admin_headers(admin), timeout=10,
                       json={"name": f"Compare {uuid.uuid4().hex[:6]}", "semester": "Test"})  # fmt: skip
        assert r.status_code == 201, r.text
        return r.json()["id"]

    cid, empty_cid, other_cid = course(), course(), course()
    staff = login_as_netid(base, admin, cid, "STAFF")
    student = login_as_netid(base, admin, cid, "STUDENT")
    other_staff = login_as_netid(base, admin, other_cid, "STAFF")
    empty_staff = login_as_netid(base, admin, empty_cid, "STAFF")

    _upload(base, cid, staff, "syllabus", "Course Syllabus",
            _zip_tree(SYLLABUS_PATH), "eval-syllabus.zip")  # fmt: skip
    _upload(base, cid, staff, "schedule", "Course Schedule",
            _zip_tree("eval/sample_data/web/schedule.html"), "eval-schedule.zip")  # fmt: skip
    _profile(base, cid, staff, "sliding-window")
    run = _run_to_end(base, cid, staff, "sliding-window")
    assert run["status"] == "succeeded", run
    r = httpx.post(f"{base}/api/courses/{cid}/rag/profiles/sliding-window/activate", headers=_h(staff), timeout=10)
    assert r.status_code == 200, r.text
    # The live default is far from the request's threshold (module docstring).
    r = httpx.patch(f"{base}/api/courses/{cid}/rag/profiles/sliding-window", json={"default_threshold": 0.99},
                    headers=_h(staff), timeout=10)  # fmt: skip
    assert r.status_code == 200, r.text
    _profile(base, cid, staff, "never-ingested")

    # A course with nothing to ingest: its run may succeed with an empty collection.
    _profile(base, empty_cid, empty_staff, "sliding-window")
    empty_run = _run_to_end(base, empty_cid, empty_staff, "sliding-window")

    w = {**stack, "cid": cid, "admin": admin, "staff": staff, "student": student,
         "other_staff": other_staff, "empty_cid": empty_cid, "empty_staff": empty_staff,
         "empty_run": empty_run}  # fmt: skip
    w["before"] = _fingerprint(w)
    return w


def _compare(w, question=IN_SCOPE, *, cid=None, token=None, headers=None, **overrides):
    body = {"question": question, **BASELINE, **overrides}
    return httpx.post(f"{w['base']}/api/courses/{cid or w['cid']}/rag/compare", json=body,
                      headers=headers if headers is not None else _h(token or w["staff"]),
                      timeout=180)  # fmt: skip


def _ok(r) -> dict:
    assert r.status_code == 200, r.text
    return r.json()


# --- the contract ----------------------------------------------------------------


def test_matched_question_has_exactly_the_contract_shape(world):
    out = _ok(_compare(world))
    assert set(out) == TOP_KEYS
    assert set(out["metrics"]) == METRIC_KEYS
    assert out["matched"] is True
    assert isinstance(out["answer"], str) and out["answer"].strip()

    chunks = out["retrieved_chunks"]
    assert len(chunks) == RAG_TOP_K  # the collection holds more than top-k entries
    assert all(set(c) == CHUNK_KEYS for c in chunks)
    scores = [c["similarity_score"] for c in chunks]
    assert scores == sorted(scores, reverse=True) and scores[0] >= 0.40
    assert {c["resource_type"] for c in chunks} <= {"syllabus", "schedule"}
    assert all(c["text"] and "#" not in c["source_url"] for c in chunks)
    # The harness's retrieval-hit check: the stored path, unencoded (§9.2).
    assert any(SYLLABUS_PATH in c["source_url"] for c in chunks)

    m = out["metrics"]
    assert all(isinstance(m[k], int) and m[k] >= 0 for k in METRIC_KEYS - {"cpu_percent"})
    assert m["generation_time_ms"] > 0
    assert isinstance(m["cpu_percent"], (int, float)) and 0 <= m["cpu_percent"] <= 100
    world["matched"] = out


def test_below_threshold_candidates_are_still_listed(world):
    # Candidates are the top-k regardless of threshold (§10.1): raise the
    # threshold just past the second score and the list doesn't change.
    first = world["matched"]["retrieved_chunks"]
    out = _ok(_compare(world, similarity_threshold=min(1.0, first[0]["similarity_score"] + 1e-6)))
    assert [(c["source_url"], c["text"]) for c in out["retrieved_chunks"]] == \
        [(c["source_url"], c["text"]) for c in first]
    assert [c["similarity_score"] for c in out["retrieved_chunks"]] == \
        pytest.approx([c["similarity_score"] for c in first])


def test_request_threshold_is_used_not_the_profile_default(world):
    # The profile's live default is 0.99 (fixture); 0.40 still matches.
    assert world["matched"]["matched"] is True
    top = world["matched"]["retrieved_chunks"][0]["similarity_score"]
    assert top < 0.99
    # And just above the top score, the same question is unmatched.
    out = _ok(_compare(world, similarity_threshold=min(1.0, top + 1e-6)))
    assert out["matched"] is False and out["answer"] is None
    assert out["metrics"]["generation_time_ms"] == 0


def test_out_of_scope_question_is_unmatched_and_skips_generation(world):
    out = _ok(_compare(world, OUT_OF_SCOPE))
    assert set(out) == TOP_KEYS
    assert out["matched"] is False and out["answer"] is None
    assert out["metrics"]["generation_time_ms"] == 0
    assert out["retrieved_chunks"], "candidates are listed even when unmatched"
    assert all(c["similarity_score"] < 0.40 for c in out["retrieved_chunks"])


def _last_prompt_tokens(w) -> int:
    """`prompt_tokens` from the backend's latest compare `rag_pipeline` log line:
    the size of the prompt actually rendered for Ollama (§7.4)."""
    logs = subprocess.run(["docker", "logs", w["db"].backend], capture_output=True, text=True).stdout
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in logs.splitlines()]
    [*_, last] = [line for line in lines if "rag_pipeline" in line and "mode=compare" in line]
    return int(re.search(r"prompt_tokens=(\d+)", last).group(1))


def test_system_prompt_is_used_literally(world):
    # Model compliance with an unusual instruction isn't deterministic at
    # 1.5B, so this checks the rendered prompt instead: 50 extra words in the
    # request's system prompt add at least 50 tokens to what Ollama is sent.
    _ok(_compare(world))
    base = _last_prompt_tokens(world)
    longer = BASELINE["system_prompt"] + " Remember:" + " always" * 50
    out = _ok(_compare(world, system_prompt=longer))
    assert out["matched"] is True and out["answer"].strip()
    assert _last_prompt_tokens(world) >= base + 50


def test_generation_model_comes_from_the_request(world):
    require_pulled_in_container(world["ollama"], "qwen2.5:3b")
    out = _ok(_compare(world, generation_model="qwen2.5:3b"))
    assert out["matched"] is True and out["answer"].strip()
    # OLLAMA_MAX_LOADED_MODELS=1: the model now loaded is the one that answered.
    ps = subprocess.run(["docker", "exec", world["ollama"], "ollama", "ps"],
                        capture_output=True, text=True, check=True).stdout  # fmt: skip
    assert "qwen2.5:3b" in ps


def test_empty_collection_is_unmatched_with_no_chunks(world):
    if world["empty_run"]["status"] != "succeeded":
        pytest.skip(f"an empty course's run ended {world['empty_run']['status']}")
    out = _ok(_compare(world, cid=world["empty_cid"], token=world["empty_staff"]))
    assert out == {"matched": False, "retrieved_chunks": [], "answer": None, "metrics": out["metrics"]}


# --- errors --------------------------------------------------------------------------


@pytest.mark.parametrize("question", [IN_SCOPE, OUT_OF_SCOPE])
@pytest.mark.parametrize("model", [UNPULLED, "qwen2.5"])  # "qwen2.5" means :latest, not a sibling tag
def test_unpulled_generation_model_is_422_with_no_fallback(world, question, model):
    assert model not in _pulled(world["ollama"]) and f"{model}:latest" not in _pulled(world["ollama"])
    r = _compare(world, question, generation_model=model)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "MODEL_UNAVAILABLE"
    assert "answer" not in r.json()


def test_missing_profile_is_404(world):
    r = _compare(world, ingestion_profile="no-such-profile")
    assert r.status_code == 404 and r.json()["error"] == "PROFILE_NOT_FOUND"


def test_profiles_are_course_scoped(world):
    # `never-ingested` exists only in cid, so empty_cid can't reach it by name.
    r = _compare(world, cid=world["empty_cid"], token=world["empty_staff"], ingestion_profile="never-ingested")
    assert r.status_code == 404 and r.json()["error"] == "PROFILE_NOT_FOUND"


def test_profile_without_a_successful_run_is_409(world):
    r = _compare(world, ingestion_profile="never-ingested")
    assert r.status_code == 409 and r.json()["error"] == "PROFILE_NOT_READY"


def test_prompt_too_long_is_422_before_retrieval(world):
    digits = "1234567890" * 1000  # 10,000 chars, one token per digit in Qwen2.5
    r = _compare(world, OUT_OF_SCOPE, system_prompt=digits)
    r2 = _compare(world, digits, system_prompt=digits)
    assert (r.status_code, r2.status_code) == (422, 422), (r.text, r2.text)
    assert r.json()["error"] == "PROMPT_TOO_LONG", r.text
    assert r2.json()["error"] == "PROMPT_TOO_LONG", r2.text


@pytest.mark.parametrize(
    "change",
    [{"similarity_threshold": 1.5}, {"similarity_threshold": "0.4"}, {"embedding_model": "x"},
     {"question": ""}],
)  # fmt: skip
def test_invalid_body_is_422(world, change):
    r = _compare(world, **change)
    assert r.status_code == 422 and r.json()["error"] == "VALIDATION_ERROR"


# --- access ----------------------------------------------------------------------------


def test_student_is_403(world):
    r = _compare(world, token=world["student"])
    assert r.status_code == 403


def test_staff_on_the_student_surface_is_403(world):
    r = _compare(world, headers=_h(world["staff"], **{"X-App-Surface": "student"}))
    assert r.status_code == 403


def test_staff_of_another_course_is_404(world):
    r = _compare(world, token=world["other_staff"])
    assert r.status_code == 404


def test_admin_with_a_missing_course_is_404(world):
    r = _compare(world, cid=10_000_000, token=world["admin"])
    assert r.status_code == 404


def test_admin_may_compare(world):
    out = _ok(_compare(world, OUT_OF_SCOPE, token=world["admin"]))
    assert out["matched"] is False


def test_unauthenticated_is_401(world):
    r = _compare(world, headers={})
    assert r.status_code == 401


# --- dry run -------------------------------------------------------------------------------


def test_compare_calls_changed_no_application_data(world):
    """Every call above (matched, unmatched, model swap, each error) left the
    database and Chroma exactly as they were (§10)."""
    after = _fingerprint(world)
    assert after["chroma"] == world["before"]["chroma"]
    assert after["autoinc"] == world["before"]["autoinc"]
    assert after["checksums"] == world["before"]["checksums"]
    db = world["db"]
    assert db.value(f"SELECT COUNT(*) FROM questions WHERE course_id = {world['cid']}") == "0"
    assert db.value("SELECT COUNT(*) FROM ai_answer_attempts") == "0"
    profile = next(p for p in httpx.get(f"{world['base']}/api/courses/{world['cid']}/rag/profiles",
                                        headers=_h(world["staff"]), timeout=10).json()
                   if p["name"] == "sliding-window")  # fmt: skip
    assert profile["default_threshold"] == pytest.approx(0.99) and profile["active"] is True


# --- service failures (last: they detach services) ------------------------------------------


def _detach(w, container: str) -> None:
    subprocess.run(["docker", "network", "disconnect", w["db"].tag, container], check=True, capture_output=True)


def _attach(w, container: str, alias: str) -> None:
    subprocess.run(["docker", "network", "connect", "--alias", alias, w["db"].tag, container],
                   check=True, capture_output=True)  # fmt: skip


def test_chroma_down_is_503(world):
    chroma = f"{world['db'].tag}-chroma"
    _detach(world, chroma)
    try:
        r = _compare(world, OUT_OF_SCOPE)
    finally:
        _attach(world, chroma, "chroma")
    assert r.status_code == 503 and r.json()["error"] == "AI_UNAVAILABLE"
    assert _ok(_compare(world, OUT_OF_SCOPE))["matched"] is False  # recovers


def test_infinity_down_is_503(world):
    infinity = next(c for c in world["attached"] if c != world["ollama"])
    _detach(world, infinity)
    try:
        r = _compare(world, OUT_OF_SCOPE)
    finally:
        _attach(world, infinity, "infinity")
    assert r.status_code == 503 and r.json()["error"] == "AI_UNAVAILABLE"


def test_ollama_down_is_503_matched_or_not_and_writes_nothing(world):
    before = _fingerprint(world)
    _detach(world, world["ollama"])
    world["attached"].remove(world["ollama"])
    for question in (IN_SCOPE, OUT_OF_SCOPE):
        r = _compare(world, question)
        assert r.status_code == 503 and r.json()["error"] == "AI_UNAVAILABLE", r.text
    assert _fingerprint(world) == before
