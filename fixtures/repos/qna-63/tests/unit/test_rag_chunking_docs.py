"""
Unit tests for markdown and PDF structure and the sliding-window fallback
(docs/design-rag.md §8.3, §8.5; §16: structural splits keep line ranges and
pages, windows respect size and overlap, section_path for markdown and PDF).

Run with:
    cd tests/unit && pytest test_rag_chunking_docs.py -v
"""

from __future__ import annotations

import io
import pathlib

import pytest
from pypdf import PdfWriter

from app.services.rag.chunking import (
    UnreadablePdf,
    chunk_markdown,
    chunk_pdf,
    chunk_web,
    decode_text,
    extract_visible_text,
    split_markdown,
    split_pdf,
    window_spans,
)
from app.services.rag.tokenization import count_content_tokens

_REPO = pathlib.Path(__file__).parents[2] / "eval" / "sample_data" / "repo"


def _paths(text: str) -> list[str]:
    return [s.section_path for s in split_markdown(text)]


def _lines(text: str, section) -> str:
    return "\n".join(text.split("\n")[section.line_start - 1 : section.line_end])


# ---------------------------------------------------------------------------
# Markdown structure
# ---------------------------------------------------------------------------


def test_atx_headings_nest_into_section_paths():
    text = (
        "Intro line\n"
        "# Project 2\n"
        "Overview text\n"
        "## Tasks ##\n"
        "task text\n"
        "### T3 —  Design\n"
        "design text\n"
        "## Submission\n"
        "submit\n"
    )
    assert _paths(text) == [
        "",
        "Project 2",
        "Project 2 > Tasks",
        "Project 2 > Tasks > T3 — Design",
        "Project 2 > Submission",
    ]


def test_section_line_ranges_and_text_match_the_original_file():
    text = "# A\n\nalpha\nbeta\n\n\n## B\ngamma\n\n"
    first, second = split_markdown(text)
    assert (first.line_start, first.line_end) == (1, 4)  # trailing blanks trimmed
    assert (second.line_start, second.line_end) == (7, 8)
    assert text[first.start : first.end] == _lines(text, first) == "# A\n\nalpha\nbeta"
    assert text[second.start : second.end] == "## B\ngamma"


def test_setext_headings():
    text = "Title\n=====\nbody\n\nSub part\n--------\nmore\n"
    sections = split_markdown(text)
    assert [s.section_path for s in sections] == ["Title", "Title > Sub part"]
    assert (sections[1].line_start, sections[1].line_end) == (5, 7)


def test_thematic_break_and_list_dashes_are_not_headings():
    text = "# A\ntext\n\n---\n\nmore\n- item\n---\nend\n"
    sections = split_markdown(text)
    assert [s.section_path for s in sections] == ["A"]
    assert sections[0].line_end == 9


def test_hashes_in_fenced_code_are_not_headings():
    text = (
        "# Setup\n"
        "```bash\n"
        "# install deps\n"
        "pip install x\n"
        "````\n"  # a longer fence still closes a ``` fence
        "## Run\n"
        "~~~\n"
        "## not a heading\n"
        "```\n"  # a ``` line doesn't close a ~~~ fence
        "~~~\n"
        "done\n"
    )
    assert _paths(text) == ["Setup", "Setup > Run"]


def test_hashtags_indented_code_and_empty_headings_are_not_split_points():
    text = "# A\n#hashtag\n    # indented code\n## \nx\n"
    sections = split_markdown(text)
    assert [s.section_path for s in sections] == ["A"]
    assert sections[0].line_end == 5


def test_heading_only_sections_are_dropped():
    assert _paths("# Tasks\n\n## T0\nbody\n## T1\n\n") == ["Tasks > T0"]


def test_crlf_and_bom_keep_line_numbers():
    text = decode_text(b"\xef\xbb\xbf# A\r\nx\r\n## B\r\ny\r\n")
    assert [
        (s.section_path, s.line_start, s.line_end) for s in split_markdown(text)
    ] == [
        ("A", 1, 2),
        ("A > B", 3, 4),
    ]


def test_sample_markdown_section_paths():
    text = decode_text((_REPO / "p2-buzzer" / "instructions.md").read_bytes())
    paths = _paths(text)
    assert (
        "Project 2: Buzzer — Instructions > Tasks > "
        "T3 — Build Context and Design Before You Code (Elephant/Goldfish)"
    ) in paths
    assert "Project 2: Buzzer — Instructions > Submission" in paths


# ---------------------------------------------------------------------------
# PDF structure
# ---------------------------------------------------------------------------


def _blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_pdf_splits_into_numbered_pages():
    pages = split_pdf((_REPO / "lecture-10" / "slides.pdf").read_bytes())
    assert [p.page for p in pages] == list(range(1, 20))
    assert pages[1].text.startswith("Today's Agenda\n1. Tokenization")
    assert all(p.text == p.text.strip() and "\n\n" not in p.text for p in pages)


def test_blank_pages_are_dropped():
    assert split_pdf(_blank_pdf()) == []


@pytest.mark.parametrize("data", [b"", b"%PDF-1.7\nnot really", b"hello"])
def test_unreadable_pdf_raises(data):
    with pytest.raises(UnreadablePdf):
        split_pdf(data)


# ---------------------------------------------------------------------------
# Sliding window (content tokens, reference tokenizer)
# ---------------------------------------------------------------------------

_PROSE = " ".join(
    f"Rule {i}: slip days waive the late deduction but never move the cutoff."
    for i in range(40)
)


def _check_windows(text: str, spans, size: int, overlap: int) -> None:
    assert spans[0][0] == 0 and spans[-1][1] == len(text)
    for a, b in spans:
        assert count_content_tokens(text[a:b]) <= size
        assert a == 0 or text[a - 1].isspace()
        assert b == len(text) or text[b].isspace()
    for (a1, b1), (a2, b2) in zip(spans, spans[1:]):
        assert a1 < a2 and b1 < b2  # progress
        assert a2 <= b1 or not text[b1:a2].strip()  # no gap
        assert count_content_tokens(text[a2:b1]) >= overlap


@pytest.mark.parametrize(
    ("size", "overlap"), [(254, 32), (128, 16), (192, 48), (40, 0)]
)
def test_windows_respect_size_and_overlap(size, overlap):
    spans = window_spans(_PROSE, 0, len(_PROSE), size, overlap)
    assert len(spans) > 1
    _check_windows(_PROSE, spans, size, overlap)


def test_unit_within_the_limit_is_one_window():
    text = "  short unit of text  "
    assert window_spans(text, 2, len(text) - 2, 254, 32) == [(2, len(text) - 2)]


def test_windows_are_offsets_into_the_full_text():
    text = "HEAD " + _PROSE + " TAIL"
    spans = window_spans(text, 5, 5 + len(_PROSE), 128, 16)
    assert spans[0][0] == 5 and spans[-1][1] == 5 + len(_PROSE)
    assert "HEAD" not in text[spans[0][0] : spans[0][1]]


def test_a_run_without_whitespace_is_still_cut_within_size():
    # 1000 tokens with no whitespace (WordPiece splits on punctuation), so no
    # word boundary exists inside it and the window has to cut mid-run.
    text = "start " + "abc-" * 500 + " end"
    spans = window_spans(text, 0, len(text), 64, 8)
    assert spans[0][0] == 0 and spans[-1][1] == len(text)
    assert all(count_content_tokens(text[a:b]) <= 64 for a, b in spans)
    for (a1, b1), (a2, b2) in zip(spans, spans[1:]):
        assert a1 < a2 < b1 < b2


@pytest.mark.parametrize("size", [5, 7, 8, 11])
def test_mid_word_cuts_never_retokenize_over_size(size):
    # A word's subword suffix can re-tokenize into more tokens on its own
    # ("electroencephalography": the last 4 pieces become 5).
    text = "-".join(["electroencephalography"] * 40)
    spans = window_spans(text, 0, len(text), size, 2)
    assert spans[-1][1] == len(text)
    assert all(count_content_tokens(text[a:b]) <= size for a, b in spans)


@pytest.mark.parametrize(("size", "overlap"), [(32, 32), (0, 0), (10, -1)])
def test_invalid_window_settings_raise(size, overlap):
    with pytest.raises(ValueError):
        window_spans(_PROSE, 0, len(_PROSE), size, overlap)


# ---------------------------------------------------------------------------
# Chunks per type
# ---------------------------------------------------------------------------


def test_markdown_chunks_map_back_to_lines():
    body = "\n".join(f"- item {i}: {_PROSE[:120]}" for i in range(30))
    text = "# Rubric\n\n" + body + "\n\n## Small\nshort\n"
    chunks = chunk_markdown(text, 64, 8)
    big = [c for c in chunks if c.section_path == "Rubric"]
    assert len(big) > 1
    lines = text.split("\n")
    for c in chunks:
        assert c.text == text[c.start : c.end]
        assert c.text in "\n".join(lines[c.line_start - 1 : c.line_end])
        assert c.text.split("\n")[0] in lines[c.line_start - 1]
        assert c.text.split("\n")[-1] in lines[c.line_end - 1]
    assert chunks[-1].text == "## Small\nshort"
    assert (chunks[-1].line_start, chunks[-1].line_end) == (34, 35)


def test_pdf_chunks_never_cross_pages():
    data = (_REPO / "lecture-10" / "slides.pdf").read_bytes()
    pages = {p.page: p.text for p in split_pdf(data)}
    chunks = chunk_pdf(split_pdf(data), 16, 4)
    assert {c.page for c in chunks} == set(pages)
    for c in chunks:
        assert c.section_path == f"page {c.page}"
        assert pages[c.page][c.start : c.end] == c.text
        assert count_content_tokens(c.text) <= 16


def test_web_chunks_are_visible_text_spans():
    html = "<h2>Late Policy</h2>" + "".join(f"<p>{_PROSE[:200]}</p>" for _ in range(8))
    visible = extract_visible_text(html)
    chunks = chunk_web(visible, 64, 8)
    assert len(chunks) > 1
    assert {c.section_path for c in chunks} == {"Late Policy"}
    for c in chunks:
        assert visible.text[c.start : c.end] == c.text
        assert count_content_tokens(c.text) <= 64


def test_chunking_is_deterministic():
    text = decode_text((_REPO / "p2-buzzer" / "instructions.md").read_bytes())
    assert chunk_markdown(text, 254, 32) == chunk_markdown(text, 254, 32)


@pytest.mark.parametrize(("size", "overlap"), [(254, 32), (224, 48)])
def test_sample_markdown_chunks_fit(size, overlap):
    for path in sorted(_REPO.rglob("*.md")):
        text = decode_text(path.read_bytes())
        for c in chunk_markdown(text, size, overlap):
            assert c.text and count_content_tokens(c.text) <= size, (path, c)
