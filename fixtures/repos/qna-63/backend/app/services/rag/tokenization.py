"""
Embedding-model registry and token counting (docs/design-rag.md §8.5, §8.6).

- **Content tokens** (chunk size and overlap) are always counted with one
  reference tokenizer, the baseline model's (MiniLM), so the `sliding-window`
  and `embedding-alt` profiles produce byte-identical chunks (§8.5).
- **The fit check** counts `document_prefix + text` with the profile model's
  *own* tokenizer, special tokens included, against that model's input limit.
  Infinity truncates over-length input silently (§17.1 M12), so an oversized
  chunk is an error here, never left to Infinity.

Tokenizer files are baked into the image (backend/Dockerfile) under
`settings.TOKENIZERS_DIR/<model id>/tokenizer.json`, pinned by revision and
sha256 in TOKENIZER_FILES below; a unit test keeps the two in step.

Two traps found in M4 (§17.1):
- MiniLM's tokenizer.json truncates and pads to 128 tokens by itself, so both
  are switched off on load; otherwise every long unit would count as 128.
- gte-Qwen2's custom tokenizer appends `<|endoftext|>` (`add_eos_token`), but
  its tokenizer.json post-processor doesn't, so that token is added to the
  count explicitly (`extra_special_tokens`).

T5 adds `truncate_query` (§7 step 2); the Qwen2.5 prompt budget lives in
prompt.py (§7.4).
"""

from __future__ import annotations

import functools
import pathlib
from dataclasses import dataclass

from tokenizers import Tokenizer

from ...config import settings

_HF = "https://huggingface.co"


@dataclass(frozen=True)
class TokenizerPin:
    revision: str
    sha256: str
    repo: str

    @property
    def url(self) -> str:
        return f"{_HF}/{self.repo}/resolve/{self.revision}/tokenizer.json"


def _pin(repo: str, revision: str, sha256: str) -> tuple[str, TokenizerPin]:
    return repo, TokenizerPin(revision=revision, sha256=sha256, repo=repo)


TOKENIZER_FILES: dict[str, TokenizerPin] = dict(
    [
        _pin(
            "sentence-transformers/all-MiniLM-L6-v2",
            "<PLACEHOLDER>",
            "<PLACEHOLDER>",
        ),
        _pin(
            "Alibaba-NLP/gte-Qwen2-1.5B-instruct",
            "<PLACEHOLDER>",
            "<PLACEHOLDER>",
        ),
        # Generator tokenizer (qwen2.5:1.5b and :3b share it), used by T5.
        _pin(
            "Qwen/Qwen2.5-1.5B-Instruct",
            "<PLACEHOLDER>",
            "<PLACEHOLDER>",
        ),
    ]
)


@dataclass(frozen=True)
class EmbeddingModel:
    id: str
    # Maximum input length, special tokens included.
    max_input_tokens: int
    dimensions: int
    # Defaults for a new profile's query_instruction / document_prefix (§8.6).
    query_instruction: str
    document_prefix: str
    # Special tokens the model adds that tokenizer.json's post-processor doesn't.
    extra_special_tokens: int = 0


REFERENCE_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
# The generator family's tokenizer (qwen2.5:1.5b and :3b share it), for sizes
# that must fit the generation context (§7 step 5, §8.4).
GENERATOR_TOKENIZER = "Qwen/Qwen2.5-1.5B-Instruct"

# Embedding models a profile may use (values verified in M4, §17.1).
EMBEDDING_MODELS: dict[str, EmbeddingModel] = {
    m.id: m
    for m in (
        EmbeddingModel(
            id="sentence-transformers/all-MiniLM-L6-v2",
            max_input_tokens=256,
            dimensions=384,
            query_instruction="",
            document_prefix="",
        ),
        EmbeddingModel(
            id="Alibaba-NLP/gte-Qwen2-1.5B-instruct",
            max_input_tokens=32768,
            dimensions=1536,
            query_instruction=(
                "Instruct: Given a web search query, retrieve relevant passages "
                "that answer the query\nQuery: "
            ),
            document_prefix="",
            extra_special_tokens=1,
        ),
    )
}


class UnknownModel(KeyError):
    """The model isn't in the registry."""


class ChunkTooLong(ValueError):
    """A chunk doesn't fit its embedding model's input limit (a run error)."""

    def __init__(self, model_id: str, tokens: int, limit: int):
        super().__init__(f"{tokens} tokens exceed {model_id}'s limit of {limit}")
        self.model_id = model_id
        self.tokens = tokens
        self.limit = limit


def embedding_model(model_id: str) -> EmbeddingModel:
    try:
        return EMBEDDING_MODELS[model_id]
    except KeyError:
        raise UnknownModel(model_id) from None


@functools.cache
def load_tokenizer(model_id: str) -> Tokenizer:
    """The baked tokenizer for `model_id`, with built-in truncation and padding off."""
    if model_id not in TOKENIZER_FILES:
        raise UnknownModel(model_id)
    path = pathlib.Path(settings.TOKENIZERS_DIR) / model_id / "tokenizer.json"
    tokenizer = Tokenizer.from_file(str(path))
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer


def count_content_tokens(text: str) -> int:
    """Content tokens in `text` by the reference tokenizer (no special tokens)."""
    return len(load_tokenizer(REFERENCE_MODEL).encode(text, add_special_tokens=False))


def count_generator_tokens(text: str) -> int:
    """Tokens in `text` as the generator sees them (no special tokens)."""
    return len(
        load_tokenizer(GENERATOR_TOKENIZER).encode(text, add_special_tokens=False)
    )


def reference_token_offsets(text: str) -> list[tuple[int, int]]:
    """(start, end) character offsets into `text` of each reference content token."""
    encoding = load_tokenizer(REFERENCE_MODEL).encode(text, add_special_tokens=False)
    return [tuple(o) for o in encoding.offsets]


def special_token_count(model_id: str) -> int:
    model = embedding_model(model_id)
    added = len(load_tokenizer(model_id).encode("", add_special_tokens=True).ids)
    return added + model.extra_special_tokens


def content_limit(model_id: str) -> int:
    """Largest chunk size, in content tokens, a profile on this model may set (§8.6)."""
    return embedding_model(model_id).max_input_tokens - special_token_count(model_id)


def model_input_tokens(model_id: str, document_prefix: str, text: str) -> int:
    """Tokens the model sees for `document_prefix + text`, special tokens included."""
    model = embedding_model(model_id)
    encoding = load_tokenizer(model_id).encode(
        document_prefix + text, add_special_tokens=True
    )
    return len(encoding.ids) + model.extra_special_tokens


def truncate_query(model_id: str, text: str) -> tuple[str, bool]:
    """Keep the leading part of a query that fits the model's input limit.

    Returns `(text, truncated)`. `text` is the full embedding input
    (`query_instruction + question`), measured with the profile model's own
    tokenizer, special tokens included (§7 step 2). Infinity would truncate
    silently (M12), so this is done here, explicitly and recorded.
    """
    limit = embedding_model(model_id).max_input_tokens
    if model_input_tokens(model_id, "", text) <= limit:
        return text, False
    offsets = load_tokenizer(model_id).encode(text, add_special_tokens=False).offsets
    keep = limit - special_token_count(model_id)
    # Cutting at a token boundary can re-tokenize differently, so re-check.
    while keep > 0:
        cut = text[: offsets[keep - 1][1]]
        if model_input_tokens(model_id, "", cut) <= limit:
            return cut, True
        keep -= 1
    return "", True


def check_fit(model_id: str, document_prefix: str, text: str) -> None:
    """Raise ChunkTooLong unless the chunk fits the model's input limit (§8.5)."""
    tokens = model_input_tokens(model_id, document_prefix, text)
    limit = embedding_model(model_id).max_input_tokens
    if tokens > limit:
        raise ChunkTooLong(model_id, tokens, limit)
