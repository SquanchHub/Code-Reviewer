"""
Shallow clone of a GitLab repository for a URL-origin resource
(docs/design-rag.md §8.2).

The token rule: GITLAB_TOKEN comes only from the environment
(`settings.GITLAB_TOKEN`). It is passed to git's child process in one
environment variable, `QNA_GIT_TOKEN`, and handed to git by a `GIT_ASKPASS`
script that never contains it. It is never in argv, the clone URL,
`.git/config` (the credential helper is disabled), logs or responses. Git's
stderr goes to a file that is only classified into an error code, never
logged.

Hardening: no system or global git config, https only, no redirects (so the
token can't be sent to another host), no symlinks in the checkout, no hooks
or templates, no submodules, shallow and single-branch. CLONE_MAX_BYTES is
enforced by polling the checkout's size, because git has no byte cap; the
whole process group is killed when it or CLONE_TIMEOUT_S is exceeded.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import stat
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import structlog

from ...config import settings
from .net_safety import UrlNotAllowed
from .resources import SnapshotContent
from .uploads import StoredFile, extension, skip_reason

logger = structlog.get_logger()

# GitLab namespace and project path segments; a leading "-" is refused so a
# segment can never be read as an option.
_SEGMENT = re.compile(r"[A-Za-z0-9_.][A-Za-z0-9_.-]*")
_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")

ASKPASS_SCRIPT = """#!/bin/sh
# GIT_ASKPASS helper: git asks for a username, then a password.
case "$1" in
  Username*) echo oauth2 ;;
  *) printf '%s\\n' "$QNA_GIT_TOKEN" ;;
esac
"""


class CloneError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def parse_project_path(url: str, host: str) -> str:
    """`https://{host}/group[/sub…]/project[.git][/]` → `group[/sub…]/project`.
    Anything else (another host or scheme, userinfo, a port other than 443,
    a query or fragment, a GitLab UI URL containing `/-/`) is refused."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise UrlNotAllowed() from None
    if (
        parts.scheme != "https"
        or (parts.hostname or "").lower() != host.lower()
        or parts.username is not None
        or "@" in parts.netloc
        or port not in (None, 443)
        or parts.query
        or parts.fragment
    ):
        raise UrlNotAllowed()
    path = parts.path.removesuffix("/").removesuffix(".git")
    segments = path.removeprefix("/").split("/")
    if (
        len(segments) < 2
        or "-" in segments  # GitLab UI URLs (/-/); _SEGMENT refuses them too
        or not all(_SEGMENT.fullmatch(s) and s not in (".", "..") for s in segments)
    ):
        raise UrlNotAllowed()
    return "/".join(segments)


def clone_command(project_path: str, dest: Path, host: str) -> list[str]:
    return [
        "git",
        "-c", "http.followRedirects=false",
        "-c", "core.symlinks=false",
        "-c", "credential.helper=",
        "-c", "protocol.allow=never",
        "-c", "protocol.https.allow=always",
        "-c", "core.hooksPath=/dev/null",
        "-c", "init.templateDir=",
        "-c", "submodule.recurse=false",
        "clone", "--depth", "1", "--single-branch", "--no-tags",
        "--no-recurse-submodules", "--quiet",
        "--", f"https://{host}/{project_path}.git", str(dest),
    ]  # fmt: skip


def git_env(home: Path, askpass: Path, token: str | None) -> dict[str, str]:
    """A minimal environment: nothing from the backend's own environment
    reaches git except PATH."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "LANG": "C",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": str(askpass),
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    if token:
        env["QNA_GIT_TOKEN"] = token
    return env


def _tree_bytes(root: Path) -> int:
    total = 0
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass  # git renames files as it goes
    return total


def _classify(stderr: str) -> str:
    text = stderr.lower()
    if any(
        s in text
        for s in ("authentication failed", "could not read password", "could not read username",
                  "access denied", "401", "403")
    ):  # fmt: skip
        return "clone_auth"
    # GitLab answers a missing project with an auth challenge too, so a
    # missing repository usually also ends up as clone_auth.
    if "not found" in text or "404" in text:
        return "clone_not_found"
    return "clone_failed"


def _kill_group(process: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


async def run_clone(
    cmd: list[str],
    env: dict[str, str],
    dest: Path,
    stderr_path: Path,
    *,
    timeout: float,
    max_bytes: int,
    poll_interval: float = 1.0,
) -> None:
    """Run the clone in its own process group, polling `dest`'s size. Raises
    CloneError(clone_timeout | clone_too_large | clone_auth |
    clone_not_found | clone_failed)."""
    with open(stderr_path, "wb") as stderr:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=stderr,
            start_new_session=True,
        )
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                await asyncio.wait_for(process.wait(), poll_interval)
                break
            except TimeoutError:
                pass
            if dest.exists() and _tree_bytes(dest) > max_bytes:
                raise CloneError("clone_too_large")
            if time.monotonic() > deadline:
                raise CloneError("clone_timeout")
    finally:
        if process.returncode is None:
            _kill_group(process)
            await process.wait()
    if process.returncode != 0:
        with open(stderr_path, "rb") as f:
            raise CloneError(_classify(f.read(65536).decode("utf-8", "replace")))
    # A clone can finish between two polls, so check the final size too.
    if dest.exists() and _tree_bytes(dest) > max_bytes:
        raise CloneError("clone_too_large")


def walk_repo(
    root: Path, *, max_files: int, max_file_bytes: int, max_total_bytes: int
) -> tuple[list[StoredFile], dict[str, int]]:
    """Collect `.md` / `.pdf` files with lstat, never following symlinks.
    A repository isn't curated for us, so an oversized file or a bad PDF is
    skipped and counted; too many kept files, or too many bytes in total,
    refuses the clone."""
    files: list[StoredFile] = []
    skipped: Counter = Counter()
    total = 0
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        if here == root and ".git" in dirnames:
            dirnames.remove(".git")
        for name in list(dirnames):
            if stat.S_ISLNK(os.lstat(here / name).st_mode):
                dirnames.remove(name)
                skipped["symlink"] += 1
        for name in filenames:
            full = here / name
            mode = os.lstat(full).st_mode
            if stat.S_ISLNK(mode):
                skipped["symlink"] += 1
                continue
            if not stat.S_ISREG(mode):
                skipped["not_a_file"] += 1
                continue
            rel = full.relative_to(root).as_posix()
            reason = skip_reason("repository", rel)
            if reason:
                skipped[reason] += 1
                continue
            size = os.lstat(full).st_size
            if size > max_file_bytes:
                skipped["file_too_large"] += 1
                continue
            fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as f:
                data = f.read(max_file_bytes + 1)
            if extension(rel) == ".pdf" and not data.startswith(b"%PDF-"):
                skipped["not_a_pdf"] += 1
                continue
            total += len(data)
            if len(files) + 1 > max_files:
                raise CloneError("too_many_files")
            if total > max_total_bytes:
                raise CloneError("clone_too_large")
            content_type = (
                "application/pdf" if extension(rel) == ".pdf" else "text/markdown"
            )
            files.append(StoredFile(rel, content_type, data))
    files.sort(key=lambda f: f.path)
    return files, dict(skipped)


async def clone_snapshot(project_path: str) -> SnapshotContent:
    """Clone `project_path` from GITLAB_HOST and return its `.md`/`.pdf`
    files, with the commit SHA as `source_ref`. The temp dir is always
    removed."""
    token = (
        settings.GITLAB_TOKEN.get_secret_value()
        if settings.gitlab_token_configured
        else None
    )
    tmp = Path(tempfile.mkdtemp(prefix="qna-clone-"))
    try:
        askpass = tmp / "askpass.sh"
        askpass.write_text(ASKPASS_SCRIPT)
        askpass.chmod(0o700)
        dest = tmp / "repo"
        env = git_env(tmp, askpass, token)
        await run_clone(
            clone_command(project_path, dest, settings.GITLAB_HOST),
            env,
            dest,
            tmp / "stderr",
            timeout=settings.CLONE_TIMEOUT_S,
            max_bytes=settings.CLONE_MAX_BYTES,
        )
        head = await asyncio.create_subprocess_exec(
            "git", "-C", str(dest), "rev-parse", "HEAD",
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        out, _ = await head.communicate()
        commit = out.decode().strip()
        if head.returncode != 0 or not _COMMIT.fullmatch(commit):
            raise CloneError("clone_failed")
        files, skipped = walk_repo(
            dest,
            max_files=settings.UPLOAD_MAX_ENTRIES,
            max_file_bytes=settings.UPLOAD_MAX_FILE_BYTES,
            max_total_bytes=settings.UPLOAD_MAX_TOTAL_BYTES,
        )
        if not files:
            raise CloneError("no_supported_files")
        return SnapshotContent(tuple(files), commit, skipped)
    except CloneError as exc:
        logger.warning("rag_clone_failed", code=exc.code)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
