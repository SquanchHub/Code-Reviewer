"""Ingestion worker (B-4): `python -m app.worker`, same image as the backend.

The queue is the `repos` table (F7): every 2 s, claim one `queued` repo with
`SELECT ... FOR UPDATE SKIP LOCKED`, so several workers never take the same repo. Then:

1. `scrubbing`: read `UPLOAD_DIR/<repo_id>.zip` safely (`app.ingest.unzip`, spec limits plus F9
   and F16), scrub every text file (`app.ingest.scrub`) and store it in `repo_files` with its
   redaction count. Binary files are not stored. Only scrubbed text is ever written.
2. `parsing`: build the Feature Graph from the stored files (`app.graph.build.build_graph`, B-5),
   then the model stages; then `ready` with `error = {"fatal": null, "parse_errors": [...]}`,
   listing the files the graph could not analyse (F5).

A rejected upload (`UnzipError`) ends as `failed` with its message in `error.fatal`, which the
student sees. Any other exception also ends as `failed`, with a generic message; the log gets
only the repo id and the exception type, never file content. The zip is deleted afterwards
either way, so an unscrubbed upload never stays on disk.
"""

from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app import models as m
from app.ai import pipeline
from app.graph.build import build_graph
from app.graph.citations import split_lines
from app.ingest.scrub import scrub_files
from app.ingest.storage import upload_path
from app.ingest.unzip import UnzipError, read_zip

POLL_INTERVAL_S = 2.0
MISSING_UPLOAD = "The uploaded file could not be found. Please upload the zip again."
INTERNAL_ERROR = "Processing failed because of an internal error. Please try the upload again."

log = logging.getLogger("viva.worker")


def claim_query() -> Select:
    """The oldest queued repo, locked so a second worker skips it (F7). SQLite ignores the lock."""
    return (
        select(m.Repo)
        .where(m.Repo.status == m.RepoStatus.queued)
        .order_by(m.Repo.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )


def run_once(db: Session, upload_dir: str | Path | None = None) -> bool:
    """Process at most one queued repo. Returns False when the queue is empty."""
    repo = db.scalars(claim_query()).first()
    if repo is None:
        db.rollback()  # release the transaction the claim opened
        return False
    repo_id = repo.id
    repo.status = m.RepoStatus.scrubbing
    db.commit()

    zip_path = upload_path(repo_id, upload_dir)
    try:
        _scrub_stage(db, repo, zip_path)
        repo.status = m.RepoStatus.parsing
        db.commit()
        parse_errors = _parse_stage(db, repo_id)
        repo.status = m.RepoStatus.ready
        repo.error = {"fatal": None, "parse_errors": parse_errors}
        db.commit()
    except UnzipError as exc:
        _fail(db, repo_id, str(exc))
        log.info("repo %s rejected: %s", repo_id, exc.code)
    except FileNotFoundError:
        _fail(db, repo_id, MISSING_UPLOAD)
        log.warning("repo %s: upload missing", repo_id)
    except Exception as exc:  # any bug must still leave the repo in a final state
        _fail(db, repo_id, INTERNAL_ERROR)
        log.error("repo %s failed: %s", repo_id, type(exc).__name__)
    finally:
        zip_path.unlink(missing_ok=True)
    return True


def _scrub_stage(db: Session, repo: m.Repo, zip_path: Path) -> None:
    texts = {}
    for entry in read_zip(zip_path):
        text = entry.text
        if text is not None:
            texts[entry.path] = text
    for path, result in scrub_files(texts).items():
        db.add(
            m.RepoFile(
                repo_id=repo.id,
                path=path,
                sha256=hashlib.sha256(result.content.encode("utf-8")).hexdigest(),
                line_count=len(split_lines(result.content)),
                content=result.content,
                redaction_count=result.redaction_count,
            )
        )
    repo.file_count = len(texts)


def _parse_stage(db: Session, repo_id: int) -> list[dict]:
    """Build the Feature Graph, then run the model stages, which never raise (workplan §4.2).
    Returns the graph's parse errors (F5)."""
    graph = build_graph(db, repo_id)
    db.commit()  # the graph is kept even if a model stage fails later
    pipeline.run_model_stages(db, repo_id)
    return graph.parse_errors


def _fail(db: Session, repo_id: int, message: str) -> None:
    db.rollback()  # drop any half-written repo_files
    repo = db.get(m.Repo, repo_id)
    if repo is None:  # deleted while it was being processed; nothing left to mark
        log.warning("repo %s: gone before it could be marked failed", repo_id)
        return
    repo.status = m.RepoStatus.failed
    repo.error = {"fatal": message, "parse_errors": []}
    db.commit()


def main() -> None:
    from app.db import SessionLocal

    logging.basicConfig(level=logging.INFO)
    log.info("worker started, polling every %.0f s", POLL_INTERVAL_S)
    while True:
        with SessionLocal() as db:
            busy = run_once(db)
        if not busy:
            time.sleep(POLL_INTERVAL_S)


if __name__ == "__main__":
    main()
