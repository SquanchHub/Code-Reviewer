"""
Unit tests for the embedding-model registry and token counting
(docs/design-rag.md §8.5, §8.6, §17.1 M4).

Run with:
    cd tests/unit && pytest test_rag_tokenization.py -v
"""

from __future__ import annotations

import pathlib
import re

import pytest

from app.services.rag import tokenization as tk
from app.services.rag.tokenization import ChunkTooLong, UnknownModel

MINILM = "sentence-transformers/all-MiniLM-L6-v2"
GTE = "Alibaba-NLP/gte-Qwen2-1.5B-instruct"
QWEN = "Qwen/Qwen2.5-1.5B-Instruct"

_DOCKERFILE = pathlib.Path(__file__).parents[2] / "backend" / "Dockerfile"


# ---------------------------------------------------------------------------
# Registry (values from M4)
# ---------------------------------------------------------------------------


def test_registry_values_match_m4():
    minilm = tk.embedding_model(MINILM)
    assert (minilm.max_input_tokens, minilm.dimensions) == (256, 384)
    assert minilm.query_instruction == "" and minilm.document_prefix == ""

    gte = tk.embedding_model(GTE)
    assert (gte.max_input_tokens, gte.dimensions) == (32768, 1536)
    assert gte.query_instruction == (
        "Instruct: Given a web search query, retrieve relevant passages "
        "that answer the query\nQuery: "
    )
    assert gte.document_prefix == ""


def test_unknown_model_is_rejected():
    with pytest.raises(UnknownModel):
        tk.embedding_model("nope/model")


def test_reference_model_is_minilm():
    assert tk.REFERENCE_MODEL == MINILM


def test_dockerfile_pins_match_registry():
    """The image bakes exactly the tokenizer files the registry pins."""
    text = _DOCKERFILE.read_text()
    adds = re.findall(
        r"ADD --checksum=sha256:([0-9a-f]{64}) \\\s*\n\s*(\S+) \\\s*\n\s*(\S+)", text
    )
    baked = {dest: (url, digest) for digest, url, dest in adds}
    assert len(baked) == len(tk.TOKENIZER_FILES)
    for model_id, pin in tk.TOKENIZER_FILES.items():
        dest = f"/opt/tokenizers/{model_id}/tokenizer.json"
        assert baked[dest] == (pin.url, pin.sha256)


# ---------------------------------------------------------------------------
# Counting: the tokenizer.json's own 128 truncation and padding must be off
# ---------------------------------------------------------------------------


def test_reference_count_is_not_truncated_or_padded():
    # MiniLM's tokenizer.json truncates and pads at 128 unless disabled (M4).
    assert tk.count_content_tokens("word " * 600) == 600
    assert tk.count_content_tokens("word") == 1


def test_content_tokens_exclude_special_tokens():
    assert tk.count_content_tokens("Late policy") == 2


def test_special_token_counts():
    assert tk.special_token_count(MINILM) == 2  # [CLS] + [SEP]
    # gte-Qwen2's custom tokenizer appends <|endoftext|>; tokenizer.json doesn't.
    assert tk.special_token_count(GTE) == 1


def test_content_limits():
    assert tk.content_limit(MINILM) == 254
    assert tk.content_limit(GTE) == 32767


def test_model_input_tokens_include_prefix_and_specials():
    assert tk.model_input_tokens(MINILM, "", "Late policy") == 4
    gte_bare = tk.model_input_tokens(GTE, "", "Late policy")
    assert gte_bare == 3  # "Late", "Ġpolicy", <|endoftext|>
    assert tk.model_input_tokens(GTE, "passage: ", "Late policy") > gte_bare


# ---------------------------------------------------------------------------
# Fit check (§16: "the fit check rejects oversized chunks")
# ---------------------------------------------------------------------------


def test_fit_check_accepts_a_chunk_at_the_limit():
    tk.check_fit(MINILM, "", "word " * 254)


def test_fit_check_rejects_an_oversized_chunk():
    with pytest.raises(ChunkTooLong) as info:
        tk.check_fit(MINILM, "", "word " * 255)
    assert info.value.tokens == 257
    assert info.value.limit == 256


def test_fit_check_counts_the_document_prefix():
    tk.check_fit(MINILM, "", "word " * 253)
    with pytest.raises(ChunkTooLong):
        tk.check_fit(MINILM, "word word ", "word " * 253)


# ---------------------------------------------------------------------------
# Offsets map tokens back to the original text (needed by the chunkers)
# ---------------------------------------------------------------------------


def test_reference_offsets_point_into_the_original_text():
    text = "Café ÜBER  late-policy"
    offsets = tk.reference_token_offsets(text)
    assert len(offsets) == tk.count_content_tokens(text)
    pieces = [text[a:b] for a, b in offsets]
    # Normalization lower-cases and strips accents, but offsets still refer to
    # the original characters, so the pieces rebuild the text minus spaces.
    assert "".join(pieces) == "CaféÜBERlate-policy"
    assert all(0 <= a < b <= len(text) for a, b in offsets)


def test_generator_tokenizer_loads():
    # Baked for T5's context budget (§7 step 5); only its availability is
    # checked here.
    assert tk.load_tokenizer(QWEN).get_vocab_size() > 150000
