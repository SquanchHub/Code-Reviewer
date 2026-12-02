"""
Unit tests for repository cloning (docs/design-rag.md §8.2; §16: GitLab
project-path parsing with subgroups, `.git` suffix, trailing slash and
rejection of `/-/` URLs).

The real clone is exercised live (see the commit message); here the clone
runner is driven with a stand-in command, so the size poll, timeout and
process-group kill are tested without network access.

Run with:
    cd tests/unit && pytest test_rag_repo.py -v
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import time

import pytest

from app.services.rag.repo import (
    ASKPASS_SCRIPT,
    CloneError,
    clone_command,
    git_env,
    parse_project_path,
    run_clone,
    walk_repo,
)
from app.services.rag.net_safety import UrlNotAllowed

HOST = "git.doit.wisc.edu"
TOKEN = "<PLACEHOLDER>"


# ---------------------------------------------------------------------------
# Project path parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "path"),
    [
        (f"https://{HOST}/group/project", "group/project"),
        (f"https://{HOST}/group/project.git", "group/project"),
        (f"https://{HOST}/group/project/", "group/project"),
        (f"https://{HOST}/group/project.git/", "group/project"),
        (
            f"https://{HOST}/cdis/cs/courses/aicoding/fa26/student-repos/p3/qna-63.git",
            "cdis/cs/courses/aicoding/fa26/student-repos/p3/qna-63",
        ),
        (f"https://{HOST.upper()}/g/p.v2_x", "g/p.v2_x"),
        (f"https://{HOST}:443/g/p", "g/p"),
    ],
)
def test_project_paths(url, path):
    assert parse_project_path(url, HOST) == path


@pytest.mark.parametrize(
    "url",
    [
        f"https://{HOST}/group/project/-/blob/main/README.md",
        f"https://{HOST}/group/project/-/tree/main",
        f"http://{HOST}/group/project",
        "https://gitlab.com/group/project",
        f"https://{HOST}.evil.com/group/project",
        f"https://user:<PLACEHOLDER>@{HOST}/group/project",
        f"https://oauth2@{HOST}/group/project",
        f"https://{HOST}:8443/group/project",
        f"https://{HOST}/project",
        f"https://{HOST}/",
        f"https://{HOST}/group/project?ref=main",
        f"https://{HOST}/group/project#readme",
        f"https://{HOST}/group/../project",
        f"https://{HOST}/group//project",
        f"https://{HOST}/group/-project",
        f"https://{HOST}/group/pro ject",
        f"https://{HOST}/group/pro%2Fject",
        f"ssh://git@{HOST}/group/project.git",
        f"git@{HOST}:group/project.git",
    ],
)
def test_rejected_repository_urls(url):
    with pytest.raises(UrlNotAllowed):
        parse_project_path(url, HOST)


# ---------------------------------------------------------------------------
# Command and environment: the token never reaches argv or the script
# ---------------------------------------------------------------------------


def test_clone_command_is_hardened_and_holds_no_secret(tmp_path):
    cmd = clone_command("group/sub/project", tmp_path / "repo", HOST)
    joined = " ".join(cmd)
    assert TOKEN not in joined and "@" not in joined
    assert cmd[0] == "git"
    for flag in (
        "http.followRedirects=false",
        "core.symlinks=false",
        "credential.helper=",
        "protocol.allow=never",
        "protocol.https.allow=always",
        "core.hooksPath=/dev/null",
    ):
        assert flag in cmd
    i = cmd.index("clone")
    assert {
        "--depth",
        "1",
        "--single-branch",
        "--no-tags",
        "--no-recurse-submodules",
    } <= set(cmd[i:])
    assert cmd[-3:] == [
        "--",
        f"https://{HOST}/group/sub/project.git",
        str(tmp_path / "repo"),
    ]


def test_git_env_carries_the_token_only_in_its_own_variable(tmp_path):
    env = git_env(tmp_path, tmp_path / "askpass.sh", TOKEN)
    assert env["QNA_GIT_TOKEN"] == TOKEN
    assert [k for k, v in env.items() if TOKEN in v] == ["QNA_GIT_TOKEN"]
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ALLOW_PROTOCOL"] == "https"
    assert env["GIT_CONFIG_NOSYSTEM"] == "1"
    assert env["GIT_CONFIG_GLOBAL"] == os.devnull
    assert env["GIT_ASKPASS"] == str(tmp_path / "askpass.sh")
    assert env["HOME"] == str(tmp_path)
    # Nothing else from the backend's own environment leaks to git.
    assert set(env) <= {
        "PATH",
        "HOME",
        "LANG",
        "GIT_TERMINAL_PROMPT",
        "GIT_ASKPASS",
        "GIT_ALLOW_PROTOCOL",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "QNA_GIT_TOKEN",
    }


def test_git_env_without_a_token(tmp_path):
    assert "QNA_GIT_TOKEN" not in git_env(tmp_path, tmp_path / "a.sh", None)


def test_askpass_script_prints_the_token_from_the_environment(tmp_path):
    assert "QNA_GIT_TOKEN" in ASKPASS_SCRIPT and TOKEN not in ASKPASS_SCRIPT
    script = tmp_path / "askpass.sh"
    script.write_text(ASKPASS_SCRIPT)
    script.chmod(0o700)
    import subprocess

    env = {"QNA_GIT_TOKEN": TOKEN, "PATH": os.environ["PATH"]}
    user = subprocess.run(
        [script, "Username for 'https://x': "], env=env, capture_output=True, text=True
    )
    password = subprocess.run(
        [script, "Password for 'https://oauth2@x': "],
        env=env,
        capture_output=True,
        text=True,
    )
    assert user.stdout == "oauth2\n"
    assert password.stdout == TOKEN + "\n"


# ---------------------------------------------------------------------------
# The clone runner: size poll, timeout, process-group kill, error codes
# ---------------------------------------------------------------------------


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _run(cmd, tmp_path, **kw):
    dest = tmp_path / "repo"
    return asyncio.run(
        run_clone(
            cmd,
            {"PATH": os.environ["PATH"]},
            dest,
            tmp_path / "stderr",
            timeout=kw.get("timeout", 10),
            max_bytes=kw.get("max_bytes", 10**6),
            poll_interval=0.05,
        )
    )


def test_successful_command(tmp_path):
    assert _run(_py("print('cloned')"), tmp_path) is None


def test_growing_clone_is_killed_at_the_byte_cap(tmp_path):
    dest = tmp_path / "repo"
    code = (
        "import os,time\n"
        f"os.makedirs({str(dest)!r}, exist_ok=True)\n"
        f"f=open(os.path.join({str(dest)!r}, 'big'),'wb')\n"
        # Bounded (about 10 s, 64 MB) so a broken kill fails the time check
        # below instead of hanging the suite.
        "for _ in range(1000):\n    f.write(b'x'*65536); f.flush(); time.sleep(0.01)\n"
    )
    start = time.monotonic()
    with pytest.raises(CloneError) as exc:
        _run(_py(code), tmp_path, max_bytes=500_000)
    assert exc.value.code == "clone_too_large"
    assert time.monotonic() - start < 5


def test_slow_clone_times_out_and_the_whole_group_dies(tmp_path):
    pidfile = tmp_path / "child.pid"
    code = (
        "import subprocess,sys,time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        f"open({str(pidfile)!r},'w').write(str(child.pid))\n"
        "time.sleep(15)\n"
    )
    with pytest.raises(CloneError) as exc:
        _run(_py(code), tmp_path, timeout=1)
    assert exc.value.code == "clone_timeout"
    child = int(pidfile.read_text())
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)  # the grandchild was killed with the group


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("fatal: Authentication failed for 'https://x/'", "clone_auth"),
        (
            "fatal: could not read Password for 'https://oauth2@x': terminal prompts disabled",
            "clone_auth",
        ),
        ("remote: HTTP Basic: Access denied", "clone_auth"),
        ("fatal: repository 'https://x/' not found", "clone_not_found"),
        (
            "fatal: unable to access 'https://x/': Could not resolve host: x",
            "clone_failed",
        ),
    ],
)
def test_git_failures_become_codes_without_echoing_stderr(tmp_path, stderr, code):
    with pytest.raises(CloneError) as exc:
        _run(_py(f"import sys; sys.stderr.write({stderr!r}); sys.exit(128)"), tmp_path)
    assert exc.value.code == code
    assert stderr not in str(exc.value)


# ---------------------------------------------------------------------------
# Walking the checkout
# ---------------------------------------------------------------------------


def _tree(root: pathlib.Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def test_walk_keeps_md_and_pdf_and_skips_symlinks(tmp_path):
    root = tmp_path / "repo"
    _tree(
        root,
        {
            "README.md": b"# R",
            "docs/guide.md": b"# G",
            "slides/l1.pdf": b"%PDF-1.4 x",
            "src/main.py": b"print()",
            ".git/config": b"[core]",
            ".git/HEAD.md": b"not content",
            "outside/secret.md": b"# secret",
        },
    )
    (root / "env.md").symlink_to("/proc/self/environ")
    (root / "linked").symlink_to(root / "outside", target_is_directory=True)
    files, skipped = walk_repo(
        root, max_files=100, max_file_bytes=10**6, max_total_bytes=10**7
    )
    assert [f.path for f in files] == [
        "README.md",
        "docs/guide.md",
        "outside/secret.md",
        "slides/l1.pdf",
    ]
    assert skipped == {"symlink": 2, "unsupported_type": 1}


def test_walk_skips_oversized_files_and_bad_pdfs(tmp_path):
    root = tmp_path / "repo"
    _tree(root, {"big.md": b"x" * 2000, "ok.md": b"# ok", "fake.pdf": b"<html>"})
    files, skipped = walk_repo(
        root, max_files=100, max_file_bytes=1000, max_total_bytes=10**7
    )
    assert [f.path for f in files] == ["ok.md"]
    assert skipped == {"file_too_large": 1, "not_a_pdf": 1}


def test_walk_caps_file_count_and_total(tmp_path):
    root = tmp_path / "repo"
    _tree(root, {f"d/{i}.md": b"x" * 100 for i in range(5)})
    with pytest.raises(CloneError) as exc:
        walk_repo(root, max_files=4, max_file_bytes=10**6, max_total_bytes=10**7)
    assert exc.value.code == "too_many_files"
    with pytest.raises(CloneError) as exc:
        walk_repo(root, max_files=100, max_file_bytes=10**6, max_total_bytes=450)
    assert exc.value.code == "clone_too_large"


def test_walk_skips_long_paths(tmp_path):
    root = tmp_path / "repo"
    deep = "/".join(["d" * 100] * 6) + "/a.md"  # 610 characters
    _tree(root, {deep: b"# deep", "a.md": b"# a"})
    files, skipped = walk_repo(
        root, max_files=100, max_file_bytes=10**6, max_total_bytes=10**7
    )
    assert [f.path for f in files] == ["a.md"] and skipped == {"path_too_long": 1}


def test_a_clone_that_finishes_before_the_first_poll_is_still_capped(tmp_path):
    dest = tmp_path / "repo"
    code = f"import os; os.makedirs({str(dest)!r}); open(os.path.join({str(dest)!r}, 'big'), 'wb').write(b'x' * 600_000)"
    with pytest.raises(CloneError) as exc:
        asyncio.run(
            run_clone(
                _py(code),
                {"PATH": os.environ["PATH"]},
                dest,
                tmp_path / "stderr",
                timeout=10,
                max_bytes=500_000,
                poll_interval=5,
            )
        )
    assert exc.value.code == "clone_too_large"
