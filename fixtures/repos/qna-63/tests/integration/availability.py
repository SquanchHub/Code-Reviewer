"""
What the environment running this suite can reach, so a test that needs
something missing is skipped with the reason instead of failing.

Some tests drive Docker themselves: they start a disposable MySQL/backend
(`disposable.py`) or pipe a script to `docker compose exec backend`. Those need
a docker CLI that reaches the daemon running the stack, from the checkout that
started it. Others need Infinity to serve an embedding model or Ollama to have
pulled a generation model. For tests with a course of their own, that is asked
of the backend's `GET /rag/status` over HTTP, through that course, so it works
without Docker and creates nothing. The live-model stack fixture, which needs
Docker anyway, asks the containers directly.

Every unavailable prerequisite goes through `unavailable()`: a skip with the
reason, or, with QNA_TESTS_REQUIRE_ALL=1, a failure, so a fully provisioned
machine can't pass by skipping. Each check runs once per session.
"""

from __future__ import annotations

import functools
import json
import os
import pathlib
import shutil
import subprocess

import httpx
import pytest

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
MINILM = "sentence-transformers/all-MiniLM-L6-v2"
BASELINE_GENERATOR = "qwen2.5:1.5b"
_DOCKER_TIMEOUT_S = 60


def unavailable(reason: str) -> None:
    """Skip for a missing prerequisite, or fail under QNA_TESTS_REQUIRE_ALL=1."""
    if os.environ.get("QNA_TESTS_REQUIRE_ALL") == "1":
        pytest.fail(f"QNA_TESTS_REQUIRE_ALL=1 but {reason}", pytrace=False)
    pytest.skip(reason)


def _docker(*args: str) -> subprocess.CompletedProcess | None:
    """Run a docker command from the repo root; None if it timed out."""
    try:
        return subprocess.run(["docker", *args], cwd=_REPO_ROOT, capture_output=True,
                              text=True, timeout=_DOCKER_TIMEOUT_S)  # fmt: skip
    except subprocess.TimeoutExpired:
        return None


# --- Docker ------------------------------------------------------------------


@functools.cache
def _docker_problem() -> str | None:
    if shutil.which("docker") is None:
        return "there is no docker CLI on PATH"
    r = _docker("info", "--format", "{{.ServerVersion}}")
    if r is None:
        return f"the docker daemon did not answer `docker info` within {_DOCKER_TIMEOUT_S} s"
    if r.returncode != 0:
        return "the docker CLI can't reach a daemon (`docker info` failed)"
    return None


def require_docker(why: str) -> None:
    if problem := _docker_problem():
        unavailable(f"needs Docker to {why}, but {problem}")


@functools.cache
def _compose_container(service: str) -> tuple[str | None, str | None]:
    """(container id, None) or (None, why not) for a running compose service."""
    r = _docker("compose", "ps", "-q", "--status", "running", service)
    if r is None:
        return None, f"`docker compose ps` did not answer within {_DOCKER_TIMEOUT_S} s"
    if r.returncode != 0:
        return None, f"`docker compose ps` failed in {_REPO_ROOT}: {r.stderr.strip()[-300:]}"
    if not (cid := r.stdout.strip()):
        return None, (f"the compose project in {_REPO_ROOT} has no running `{service}` container "
                      "(run pytest from the checkout that started the stack)")  # fmt: skip
    return cid, None


def require_compose_service(service: str, why: str) -> str:
    """The running container's id, for tests that `docker compose exec` into it."""
    require_docker(why)
    cid, problem = _compose_container(service)
    if problem:
        unavailable(f"needs the stack's `{service}` container to {why}, but {problem}")
    return cid


@functools.cache
def _compose_backend_image() -> tuple[str | None, str | None]:
    r = _docker("compose", "config", "--images")
    if r is None:
        return None, f"`docker compose config` did not answer within {_DOCKER_TIMEOUT_S} s"
    if r.returncode != 0:
        return None, f"`docker compose config` failed in {_REPO_ROOT}: {r.stderr.strip()[-300:]}"
    image = next((i for i in r.stdout.split() if i.endswith("backend") or "backend:" in i), None)
    return (image, None) if image else (None, "the compose file names no backend image")


@functools.cache
def _image_problem(image: str) -> str | None:
    r = _docker("image", "inspect", image)
    if r is None:
        return f"`docker image inspect` did not answer within {_DOCKER_TIMEOUT_S} s"
    if r.returncode != 0:
        return "it isn't built on this machine (`docker compose build backend`)"
    return None


def require_backend_image(why: str) -> str:
    """The compose project's built backend image, for disposable backends."""
    require_docker(why)
    image, problem = _compose_backend_image()
    if problem:
        unavailable(f"needs the backend image to {why}, but {problem}")
    if problem := _image_problem(image):
        unavailable(f"needs the image `{image}` to {why}, but {problem}")
    return image


# --- Models, for tests with their own course: GET /rag/status ----------------

_status_cache: dict[str, dict] = {}


def rag_status(base_url: str, course_id: int, staff_token: str) -> dict:
    """The stack's /rag/status, read through the calling test's own course
    (creating nothing) and cached for the session: the services and models it
    reports don't depend on the course."""
    if base_url not in _status_cache:
        r = httpx.get(f"{base_url}/api/courses/{course_id}/rag/status",
                      headers={"Authorization": f"Bearer {staff_token}"}, timeout=30.0)  # fmt: skip
        r.raise_for_status()
        _status_cache[base_url] = r.json()
    return _status_cache[base_url]


def require_embedding_model(base_url: str, course_id: int, staff_token: str, model: str = MINILM) -> None:
    status = rag_status(base_url, course_id, staff_token)
    if status["infinity"] != "up":
        unavailable(f"needs Infinity serving {model}, but Infinity is down or still starting")
    if model not in status["served_embedding_models"]:
        unavailable(f"needs Infinity serving {model}, but it serves "
                    f"{status['served_embedding_models'] or 'nothing'} (INFINITY_MODELS in .env)")  # fmt: skip


def require_chroma(base_url: str, course_id: int, staff_token: str) -> None:
    if rag_status(base_url, course_id, staff_token)["chroma"] != "up":
        unavailable("needs Chroma, but it is down or still starting")


# --- Models, asked of the stack's containers (for the live-model fixture) -----


def _container_json(cid: str, *cmd: str) -> object | None:
    r = _docker("exec", cid, *cmd)
    if r is None or r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def require_served_in_container(infinity_cid: str, model: str = MINILM) -> None:
    """Infinity (in its container, which has curl) serves `model`."""
    body = _container_json(infinity_cid, "curl", "-fsS", "http://localhost:7997/models")
    served = [m.get("id") for m in body.get("data", [])] if isinstance(body, dict) else None
    if served is None:
        unavailable(f"needs Infinity serving {model}, but its /models didn't answer (still starting?)")
    if model not in served:
        unavailable(f"needs Infinity serving {model}, but it serves {served or 'nothing'} "
                    "(INFINITY_MODELS in .env)")  # fmt: skip


def pulled_in_container(ollama_cid: str) -> list[str] | None:
    """The models Ollama (in its container) has pulled; None if it didn't answer."""
    r = _docker("exec", ollama_cid, "ollama", "list")
    if r is None or r.returncode != 0:
        return None
    return [line.split()[0] for line in r.stdout.splitlines()[1:] if line.strip()]


def require_pulled_in_container(ollama_cid: str, model: str = BASELINE_GENERATOR) -> None:
    pulled = pulled_in_container(ollama_cid)
    if pulled is None:
        unavailable(f"needs Ollama with {model} pulled, but `ollama list` didn't answer")
    if model not in pulled:
        unavailable(f"needs Ollama with {model} pulled, but it has {pulled or 'no models'} "
                    "(ollama-init may still be pulling)")  # fmt: skip
