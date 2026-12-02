"""
Disposable MySQL (and optionally a backend) for integration tests that must
not touch the dev database (docs/design-rag.md §5, §6.10).

Each instance uses its own Docker network and a `mysql:8.0` container with
data on tmpfs; `stop()` removes everything. The backend runs from the built
backend image with this repository's `backend/` mounted read-only, so it
exercises the working-tree code. Needs Docker and `docker compose build backend`;
without them, the test using it is skipped with the reason (availability.py).
"""

from __future__ import annotations

import pathlib
import re
import subprocess
import time
import uuid

from .availability import require_backend_image

_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent
_DB_PASSWORD = "<PLACEHOLDER>"
_DB_URL = f"mysql+asyncmy://app_user:{_DB_PASSWORD}@mysql:3306/qna"


class DisposableDb:
    """A throwaway MySQL, plus Redis and the backend if `start_backend()` is called."""

    def __init__(self) -> None:
        self.image = require_backend_image("run a disposable MySQL and backend")
        self.tag = f"qna-disposable-{uuid.uuid4().hex[:8]}"
        self.mysql = f"{self.tag}-mysql"
        self.redis = f"{self.tag}-redis"
        self.backend = f"{self.tag}-backend"

    def start(self) -> None:
        subprocess.run(["docker", "network", "create", self.tag], check=True, capture_output=True)
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", self.mysql, "--network", self.tag,
             "--network-alias", "mysql", "--tmpfs", "/var/lib/mysql",
             "-e", "MYSQL_ROOT_PASSWORD=<PLACEHOLDER>", "-e", "MYSQL_DATABASE=qna",
             "-e", "MYSQL_USER=app_user", "-e", f"MYSQL_PASSWORD={_DB_PASSWORD}",
             "mysql:8.0"],
            check=True, capture_output=True,
        )
        deadline = time.time() + 180
        while time.time() < deadline:
            # The entrypoint restarts mysqld once after init, so require a real query.
            if self.sql("SELECT 1", check=False).returncode == 0:
                time.sleep(2)
                if self.sql("SELECT 1", check=False).returncode == 0:
                    return
            time.sleep(2)
        raise RuntimeError("disposable MySQL did not become ready")

    def start_backend(self, extra_env: dict[str, str] | None = None) -> str:
        """Migrate to head and serve the API; returns its base URL.

        Settings other than the database and Redis come from the repo's .env
        (as in dev), so the bootstrap admin matches what conftest logs in as.
        """
        up = self.alembic("upgrade", "head")
        if up.returncode != 0:
            raise RuntimeError(f"alembic upgrade failed: {up.stderr[-2000:]}")
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", self.redis, "--network", self.tag,
             "--network-alias", "redis", "redis:7.0-alpine"],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", self.backend, *self._backend_env(),
             *[a for k, v in (extra_env or {}).items() for a in ("-e", f"{k}={v}")],
             "-p", "127.0.0.1::8000", self.image,
             "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"],
            check=True, capture_output=True,
        )
        port = subprocess.run(
            ["docker", "port", self.backend, "8000/tcp"], capture_output=True, text=True, check=True
        ).stdout.split(":")[-1].strip()
        return f"http://127.0.0.1:{port}"

    def stop(self) -> None:
        subprocess.run(["docker", "rm", "-f", self.backend, self.redis], capture_output=True)
        subprocess.run(["docker", "rm", "-f", self.mysql], capture_output=True)
        subprocess.run(["docker", "network", "rm", self.tag], capture_output=True)

    def sql(self, statement: str, *, check: bool = True) -> subprocess.CompletedProcess:
        result = subprocess.run(
            ["docker", "exec", "-e", f"MYSQL_PWD={_DB_PASSWORD}", self.mysql,
             "mysql", "-uapp_user", "--default-character-set=utf8mb4", "-N", "-B",
             "qna", "-e", statement],
            capture_output=True, text=True,
        )
        if check and result.returncode != 0:
            raise AssertionError(f"SQL failed: {statement}\n{result.stderr}")
        return result

    def value(self, statement: str) -> str:
        return self.sql(statement).stdout.strip()

    def _backend_env(self) -> list[str]:
        env_file = _REPO_ROOT / ".env"
        return [
            "--network", self.tag,
            *(["--env-file", str(env_file)] if env_file.exists() else []),
            "-e", f"DATABASE_URL={_DB_URL}", "-e", "REDIS_URL=redis://redis:6379/0",
            "-e", "APP_ENV=development", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-v", f"{_REPO_ROOT / 'backend'}:/app:ro", "-w", "/app",
        ]

    def _backend(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["docker", "run", "--rm", "-i", *self._backend_env(), self.image, *args],
            input=stdin, capture_output=True, text=True,
        )

    def alembic(self, *args: str) -> subprocess.CompletedProcess:
        return self._backend(["alembic", *args])

    def python(self, script: str) -> subprocess.CompletedProcess:
        return self._backend(["python", "-"], stdin=script)

    def revision(self) -> str:
        out = self.alembic("current").stdout
        return out.split()[0] if out.split() else ""

    def posts_ddl(self) -> str:
        ddl = self.sql("SHOW CREATE TABLE posts").stdout.split("\t", 1)[1]
        return re.sub(r" AUTO_INCREMENT=\d+", "", ddl.replace("\\n", "\n"))

    def tables(self) -> set[str]:
        return set(self.sql("SHOW TABLES").stdout.split())


def error_code(result: subprocess.CompletedProcess) -> str | None:
    """The MySQL error number from a failed `sql()` call, e.g. "3819"."""
    match = re.search(r"ERROR (\d+)", result.stderr)
    return match.group(1) if match else None
