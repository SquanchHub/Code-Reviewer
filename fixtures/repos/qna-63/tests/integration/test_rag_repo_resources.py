"""
Integration tests for URL-origin repositories (docs/design-rag.md §8.2, §13).

The real clone targets this project's own GitLab repository. With
GITLAB_TOKEN set in .env, registration must succeed; without it, it must be
refused as an auth failure (the repository is private), and nothing about
the token or git's output may appear in the response.

Run with:
    cd tests/integration && pytest test_rag_repo_resources.py -v
"""

from __future__ import annotations

import pathlib
import re

import httpx
import pytest

from .availability import unavailable

_ROOT = pathlib.Path(__file__).parents[2]
HOST = "git.doit.wisc.edu"
THIS_REPO = f"https://{HOST}/cdis/cs/courses/aicoding/fa26/student-repos/p3/qna-63.git"


def _token_configured() -> bool:
    env = _ROOT / ".env"
    if not env.exists():
        return False
    for line in env.read_text().splitlines():
        key, _, value = line.partition("=")
        if key.strip() == "GITLAB_TOKEN":
            return bool(value.strip())
    return False


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _register(base_url, course_id, token, url):
    return httpx.post(
        f"{base_url}/api/courses/{course_id}/rag/resources",
        json={"type": "repository", "url": url, "display_name": "Repo"},
        headers=_h(token),
        timeout=180.0,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/gitlab-org/gitlab.git",
        f"https://{HOST}/group/project/-/blob/main/README.md",
        f"http://{HOST}/group/project.git",
        f"https://oauth2:<PLACEHOLDER>@{HOST}/group/project.git",
        f"https://{HOST}/group/project?private_token=x",
        f"https://{HOST}/project-only",
        f"ssh://git@{HOST}/group/project.git",
        f"https://{HOST}/group/../../etc",
    ],
)
def test_repository_urls_outside_the_rules_are_422(base_url, course_id, staff_token, url):
    r = _register(base_url, course_id, staff_token, url)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "URL_NOT_ALLOWED"


def test_clone_this_project(base_url, course_id, staff_token):
    r = _register(base_url, course_id, staff_token, THIS_REPO)
    if r.status_code == 502 and r.json()["error"] == "CLONE_FAILED":
        unavailable(f"needs {HOST} reachable from the backend container, but the clone failed to connect")
    if not _token_configured():
        assert r.status_code == 502, r.text
        assert r.json() == {"error": r.json()["error"], "message": "The repository could not be cloned"}
        assert r.json()["error"] in ("CLONE_AUTH", "CLONE_NOT_FOUND")
        return
    assert r.status_code == 201, r.text
    res = r.json()
    assert res["project_path"] == "cdis/cs/courses/aicoding/fa26/student-repos/p3/qna-63"
    snap = res["current_snapshot"]
    assert re.fullmatch(r"[0-9a-f]{40}", snap["source_ref"])
    paths = [f["path"] for f in snap["files"]]
    # The clone is of the default branch (main), so assert files that are on main.
    assert "docs/schedule.md" in paths
    assert "eval/sample_data/repo/lecture-10/slides.pdf" in paths
    assert all(p.endswith((".md", ".pdf")) for p in paths)
    assert snap["skipped"].get("unsupported_type", 0) > 0
