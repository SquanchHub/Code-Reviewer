"""Where an uploaded zip waits for the worker (B-3 writes it, B-4 reads and deletes it).

One rule for both sides: `UPLOAD_DIR/<repo_id>.zip`. The name comes from the repo id, never
from the uploaded file name, so a hostile name can't choose the path.
"""

from __future__ import annotations

from pathlib import Path

from app.config import get_settings


def upload_path(repo_id: int, upload_dir: str | Path | None = None) -> Path:
    base = Path(upload_dir if upload_dir is not None else get_settings().UPLOAD_DIR)
    return base / f"{int(repo_id)}.zip"
