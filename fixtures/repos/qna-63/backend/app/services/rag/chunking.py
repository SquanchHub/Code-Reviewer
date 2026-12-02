"""
Structural splitting and chunking (docs/design-rag.md §8.3, §8.5).

Web pages (syllabus, schedule):
- `extract_visible_text` strips markup to the page's *visible text* as a list
  of blocks joined by "\\n", recording each block's character offsets. The
  rendered-text viewer (§9.4) shows this same text, so fragment snippets taken
  from it match the viewer by construction.
- `split_web_sections` splits that text at h1–h4 into sections, each carrying
  its `section_path`.
- `text_fragment` forms the Text Fragment snippets (`frag_start`,
  `frag_end`) for a span, at ingestion time (§9.1, §9.2).

Markdown: `split_markdown` splits at ATX/Setext headings (never inside fenced
code), keeping 1-based line ranges in the original file.

PDF: `split_pdf` gives one unit per page; chunks never cross pages.

Fallback: `window_spans` is a sliding window over content tokens of the
reference tokenizer (§8.5), applied by `chunk_web` / `chunk_markdown` /
`chunk_pdf` only to a unit over the profile's size for its type.

No heading prefix is added to any chunk: a chunk's text is exactly a span of
its source text (§8.3).
"""

from __future__ import annotations

import bisect
import io
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup, Comment, Declaration, Doctype, NavigableString, Tag
from bs4.element import CData, ProcessingInstruction
from pypdf import PdfReader

from .tokenization import count_content_tokens, reference_token_offsets

# ---------------------------------------------------------------------------
# Visible text
# ---------------------------------------------------------------------------

# Never rendered, or page chrome rather than content (§8.3).
_DROPPED_TAGS = frozenset(
    {"script", "style", "nav", "header", "footer", "noscript", "head", "template"}
)
# Elements that start and end a block of text. `br` also ends a line.
_BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "caption", "dd", "details",
        "dialog", "div", "dl", "dt", "fieldset", "figcaption", "figure", "form",
        "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "main", "ol", "p", "pre",
        "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead",
        "tr", "ul",
    }
)  # fmt: skip
_SPLIT_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4}
# Screen-reader-only text (Bootstrap 4 / 5 class names): clipped off-screen, so
# not visible, and on real course pages it is noise such as "Skip to main
# content" and "(opens in new tab)" after every link.
_SCREEN_READER_ONLY_CLASSES = frozenset({"sr-only", "visually-hidden"})
_SKIPPED_STRINGS = (Comment, Declaration, Doctype, ProcessingInstruction, CData)


@dataclass(frozen=True)
class Block:
    start: int
    end: int
    # 1–4 for an h1–h4 heading (a split point); None otherwise.
    heading_level: int | None = None


@dataclass(frozen=True)
class VisibleText:
    text: str
    blocks: tuple[Block, ...]


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _is_hidden(tag: Tag) -> bool:
    return (
        tag.has_attr("hidden")
        or str(tag.get("aria-hidden", "")).lower() == "true"
        or not _SCREEN_READER_ONLY_CLASSES.isdisjoint(tag.get("class") or ())
    )


def extract_visible_text(html: str | bytes, encoding: str | None = None) -> VisibleText:
    """Visible text of an HTML page, as blocks joined by "\\n".

    Bytes are decoded by BeautifulSoup, honouring a declared charset, or
    `encoding` when given (the HTTP charset of a fetched page). Whitespace
    inside a block is collapsed to single spaces; empty blocks are dropped.
    """
    if isinstance(html, bytes) and encoding:
        soup = BeautifulSoup(html, "html.parser", from_encoding=encoding)
    else:
        soup = BeautifulSoup(html, "html.parser")
    parts: list[str] = []
    blocks: list[Block] = []
    pending: list[str] = []
    length = 0

    def flush(heading_level: int | None = None) -> None:
        nonlocal length
        text = _collapse("".join(pending))
        pending.clear()
        if not text:
            return
        if parts:
            parts.append("\n")
            length += 1
        blocks.append(Block(length, length + len(text), heading_level))
        parts.append(text)
        length += len(text)

    def walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, _SKIPPED_STRINGS):
                continue
            if isinstance(child, NavigableString):
                pending.append(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            if name in _DROPPED_TAGS or _is_hidden(child):
                continue
            if name == "br":
                flush()
                continue
            if name in _SPLIT_HEADINGS:
                flush()
                walk(child)
                flush(_SPLIT_HEADINGS[name])
                continue
            if name in _BLOCK_TAGS:
                flush()
                walk(child)
                flush()
                continue
            walk(child)

    walk(soup)
    flush()
    return VisibleText("".join(parts), tuple(blocks))


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WebSection:
    # Heading texts from h1 down to this section's own heading, joined " > ";
    # "" for content before the first heading (§8.3).
    section_path: str
    vis_start: int
    vis_end: int


def split_web_sections(visible: VisibleText) -> list[WebSection]:
    """Split at h1–h4. Each section runs from its heading to the next heading
    of any level. A section holding only its heading (e.g. "Week 1" directly
    followed by its days) is dropped: its text adds nothing to retrieval, and
    the heading still appears in the sub-sections' section_path."""
    sections: list[WebSection] = []
    stack: list[tuple[int, str]] = []
    path = ""
    start = end = None
    has_body = False

    def close() -> None:
        if start is not None and has_body:
            sections.append(WebSection(path, start, end))

    for block in visible.blocks:
        if block.heading_level is not None:
            close()
            while stack and stack[-1][0] >= block.heading_level:
                stack.pop()
            stack.append((block.heading_level, visible.text[block.start : block.end]))
            path = " > ".join(text for _, text in stack)
            start, end, has_body = block.start, block.end, False
        else:
            if start is None:
                start = block.start
            end, has_body = block.end, True
    close()
    return sections


# ---------------------------------------------------------------------------
# Text Fragment snippets (§9.2)
# ---------------------------------------------------------------------------

FRAGMENT_WORDS = 6

_WORD = re.compile(r"\S+")


def _first_occurrence(text: str, snippet: str, pos: int) -> re.Match | None:
    """How a browser finds a fragment snippet: case-insensitive, on whole-word
    boundaries, never across a block boundary (snippets never hold "\\n")."""
    pattern = r"(?<!\w)" + re.escape(snippet) + r"(?!\w)"
    return re.compile(pattern, re.IGNORECASE).search(text, pos)


def text_fragment(
    visible: VisibleText, start: int, end: int
) -> tuple[str, str | None] | None:
    """`(frag_start, frag_end)` locating `visible.text[start:end]`, or None.

    Partial words at either edge of the span are left out. Each snippet lies
    within a single block. A snippet starts at FRAGMENT_WORDS words and grows
    (within its block) until the browser's first match is ours; if none is,
    there is no fragment and the citation falls back to the base URL. A short
    single-block span is one snippet: `(whole text, None)`.
    """
    text = visible.text
    # (start, end) of each word in the span; a word cut by the span edge shows
    # up truncated at that edge, which the two checks below detect.
    words = [(m.start(), m.end()) for m in _WORD.finditer(text, start, end)]
    if words and words[0][0] == start and start > 0 and not text[start - 1].isspace():
        words = words[1:]
    if words and words[-1][1] == end and end < len(text) and not text[end].isspace():
        words = words[:-1]
    if not words:
        return None
    span_start, span_end = words[0][0], words[-1][1]

    def block_of(pos: int) -> Block:
        return next(b for b in visible.blocks if b.start <= pos < b.end)

    first, last = block_of(span_start), block_of(span_end - 1)
    head = [w for w in words if w[1] <= first.end]
    tail = [w for w in words if w[0] >= last.start]

    if first == last and len(words) <= 2 * FRAGMENT_WORDS:
        snippet = text[span_start:span_end]
        m = _first_occurrence(text, snippet, 0)
        return (snippet, None) if m and m.start() == span_start else None

    start_snippet = start_match = None
    for n in range(min(FRAGMENT_WORDS, len(head)), len(head) + 1):
        candidate = text[head[0][0] : head[n - 1][1]]
        m = _first_occurrence(text, candidate, 0)
        if m and m.start() == span_start:
            start_snippet, start_match = candidate, m
            break
    if start_snippet is None:
        return None
    used = len(start_snippet.split(" ")) if first == last else 0

    for n in range(min(FRAGMENT_WORDS, len(tail)), len(tail) - used + 1):
        candidate = text[tail[-n][0] : tail[-1][1]]
        m = _first_occurrence(text, candidate, start_match.end())
        if m and m.end() == span_end:
            return start_snippet, candidate
    return None


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------


def decode_text(data: bytes) -> str:
    """Decode a text file: UTF-8 (a BOM is dropped), undecodable bytes replaced,
    and line endings normalised to "\\n" so line numbers match the file."""
    text = data.decode("utf-8-sig", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass(frozen=True)
class MarkdownSection:
    section_path: str
    # 1-based, inclusive, in the original file.
    line_start: int
    line_end: int
    # Character offsets of the same span in the decoded text.
    start: int
    end: int


_ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_ATX_CLOSING = re.compile(r"(?:^|[ \t]+)#+$")
_SETEXT = re.compile(r" {0,3}(=+|-+)[ \t]*$")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
# Lines that can't be (or continue) a paragraph that becomes a Setext heading.
_NOT_PARAGRAPH = re.compile(r" {0,3}(?:[-*+][ \t]|\d+[.)][ \t]|>|\|)")


def _headings(lines: list[str]) -> list[tuple[int, int, int, str]]:
    """(first line index, last line index, level, text) of each non-empty
    heading. A Setext heading spans its paragraph and underline."""
    found = []
    fence: str | None = None
    paragraph: int | None = None  # first line of the open paragraph
    for i, line in enumerate(lines):
        if fence is not None:
            m = _FENCE.match(line)
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                if not line[m.end() :].strip():
                    fence = None
            continue
        m = _FENCE.match(line)
        if m:
            fence, paragraph = m.group(1), None
            continue
        if not line.strip():
            paragraph = None
            continue
        m = _ATX.match(line)
        if m:
            text = _collapse(_ATX_CLOSING.sub("", m.group(2) or ""))
            if text:
                found.append((i, i, len(m.group(1)), text))
            paragraph = None
            continue
        m = _SETEXT.match(line)
        if m and paragraph is not None:
            text = _collapse(" ".join(lines[paragraph:i]))
            found.append((paragraph, i, 1 if m.group(1)[0] == "=" else 2, text))
            paragraph = None
            continue
        if paragraph is None and not (
            _NOT_PARAGRAPH.match(line) or line.startswith(("    ", "\t"))
        ):
            paragraph = i
        elif paragraph is not None and _NOT_PARAGRAPH.match(line):
            paragraph = None
    return found


def split_markdown(text: str) -> list[MarkdownSection]:
    """Split at headings. A section runs from its heading to the next heading of
    any level, minus trailing blank lines; heading-only sections are dropped,
    as for web pages (§8.3)."""
    lines = text.split("\n")
    line_offsets = [0]
    for line in lines[:-1]:
        line_offsets.append(line_offsets[-1] + len(line) + 1)

    sections: list[MarkdownSection] = []
    stack: list[tuple[int, str]] = []

    def add(path: str, first: int, body_from: int, stop: int) -> None:
        last = stop - 1
        while last >= first and not lines[last].strip():
            last -= 1
        if not any(lines[j].strip() for j in range(body_from, last + 1)):
            return
        sections.append(
            MarkdownSection(
                path,
                first + 1,
                last + 1,
                line_offsets[first],
                line_offsets[last] + len(lines[last]),
            )
        )

    headings = _headings(lines)
    first_heading = headings[0][0] if headings else len(lines)
    preamble = next((j for j in range(first_heading) if lines[j].strip()), None)
    if preamble is not None:
        add("", preamble, preamble, first_heading)
    for n, (first, last, level, heading) in enumerate(headings):
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, heading))
        stop = headings[n + 1][0] if n + 1 < len(headings) else len(lines)
        add(" > ".join(t for _, t in stack), first, last + 1, stop)
    return sections


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


class UnreadablePdf(ValueError):
    """The bytes can't be parsed as a PDF, or it's encrypted."""


@dataclass(frozen=True)
class PdfPage:
    page: int  # 1-based
    text: str


def split_pdf(data: bytes) -> list[PdfPage]:
    """One unit per page with extractable text (pages without any, such as
    image-only slides, are dropped). Lines are stripped and blank lines
    removed, so a chunk's offsets are into this normalised page text."""
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise UnreadablePdf("encrypted")
        pages = []
        for n, page in enumerate(reader.pages, start=1):
            raw = page.extract_text() or ""
            text = "\n".join(s for s in (line.strip() for line in raw.split("\n")) if s)
            if text:
                pages.append(PdfPage(n, text))
    except UnreadablePdf:
        raise
    except Exception as exc:  # pypdf raises many types on malformed input
        raise UnreadablePdf(type(exc).__name__) from None
    return pages


# ---------------------------------------------------------------------------
# Sliding-window fallback (§8.5)
# ---------------------------------------------------------------------------


def window_spans(
    text: str, start: int, end: int, size: int, overlap: int
) -> list[tuple[int, int]]:
    """Character spans of `text[start:end]`, each at most `size` content tokens
    (reference tokenizer), consecutive spans sharing at least `overlap` tokens.

    A unit within `size` is one span. Otherwise each window ends at the last
    whitespace within its final quarter, and the next one starts at the
    latest word start (within a quarter window before that point) that keeps
    at least `overlap` tokens, so words aren't split. With no whitespace in
    that range (a long URL or identifier), the window cuts between tokens
    with exactly `overlap` tokens shared.
    """
    if not 0 <= overlap < size:
        raise ValueError(f"need 0 <= overlap < size, got {overlap}, {size}")
    unit = text[start:end]
    offsets = [(start + a, start + b) for a, b in reference_token_offsets(unit)]
    if not offsets:
        return []
    if len(offsets) <= size:
        return [(offsets[0][0], offsets[-1][1])]

    n = len(offsets)
    slack = size // 4
    word_start = [a == 0 or text[a - 1].isspace() for a, _ in offsets]
    word_end = [b == len(text) or text[b].isspace() for _, b in offsets]
    spans = []
    s = 0
    while True:
        e = min(s + size, n) - 1
        if e < n - 1:
            e = next(
                (j for j in range(e, e - slack - 1, -1) if j > s and word_end[j]), e
            )
        # A window cut inside a word can re-tokenize to a few more tokens.
        while (
            e > s and count_content_tokens(text[offsets[s][0] : offsets[e][1]]) > size
        ):
            e -= 1
        spans.append((offsets[s][0], offsets[e][1]))
        if e == n - 1:
            return spans
        want = max(e + 1 - overlap, s + 1)
        s = next(
            (j for j in range(want, max(want - slack, s + 1) - 1, -1) if word_start[j]),
            want,
        )


# ---------------------------------------------------------------------------
# Chunks
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Chunk:
    text: str
    section_path: str
    # Offsets into the source text: the visible text (web), the decoded file
    # (markdown) or the normalised page text (PDF).
    start: int
    end: int
    line_start: int | None = None
    line_end: int | None = None
    page: int | None = None


def _within_limit(text: str, start: int, end: int, size: int) -> bool:
    return count_content_tokens(text[start:end]) <= size


def _windows(text: str, start: int, end: int, size: int, overlap: int):
    if _within_limit(text, start, end, size):
        return [(start, end)]
    return window_spans(text, start, end, size, overlap)


def chunk_web(visible: VisibleText, size: int, overlap: int) -> list[Chunk]:
    return [
        Chunk(visible.text[a:b], s.section_path, a, b)
        for s in split_web_sections(visible)
        for a, b in _windows(visible.text, s.vis_start, s.vis_end, size, overlap)
    ]


def chunk_markdown(text: str, size: int, overlap: int) -> list[Chunk]:
    line_offsets = [0] + [m.end() for m in re.finditer("\n", text)]

    def line_of(pos: int) -> int:
        return bisect.bisect_right(line_offsets, pos)

    return [
        Chunk(text[a:b], s.section_path, a, b, line_of(a), line_of(b - 1))
        for s in split_markdown(text)
        for a, b in _windows(text, s.start, s.end, size, overlap)
    ]


def chunk_pdf(pages: list[PdfPage], size: int, overlap: int) -> list[Chunk]:
    return [
        Chunk(p.text[a:b], f"page {p.page}", a, b, page=p.page)
        for p in pages
        for a, b in _windows(p.text, 0, len(p.text), size, overlap)
    ]
