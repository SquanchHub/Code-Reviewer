"""
Shared unit-test setup.

The RAG tokenizers are baked into the backend image under /opt/tokenizers
(backend/Dockerfile). On a developer machine they aren't there, so this points
TOKENIZERS_DIR at a user cache and fetches each pinned tokenizer.json once,
checking its sha256 against the registry in app/services/rag/tokenization.py.
This runs before any test module imports app.config.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import urllib.request

_IMAGE_DIR = pathlib.Path("/opt/tokenizers")
_CACHE_DIR = pathlib.Path.home() / ".cache" / "qna-tokenizers"

if "TOKENIZERS_DIR" not in os.environ and not _IMAGE_DIR.exists():
    os.environ["TOKENIZERS_DIR"] = str(_CACHE_DIR)

from app.services.rag.tokenization import TOKENIZER_FILES  # noqa: E402


def _ensure_tokenizers() -> None:
    root = pathlib.Path(os.environ.get("TOKENIZERS_DIR", _IMAGE_DIR))
    for model_id, pin in TOKENIZER_FILES.items():
        dest = root / model_id / "tokenizer.json"
        if (
            dest.exists()
            and hashlib.sha256(dest.read_bytes()).hexdigest() == pin.sha256
        ):
            continue
        data = urllib.request.urlopen(pin.url, timeout=60).read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != pin.sha256:
            raise RuntimeError(f"{model_id} tokenizer.json checksum mismatch: {digest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)


_ensure_tokenizers()
