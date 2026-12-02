"""
Unit tests for web-page structure: visible text, section splitting and
Text Fragment snippets (docs/design-rag.md §8.3, §9.1, §9.2).

Run with:
    cd tests/unit && pytest test_rag_chunking_web.py -v
"""

from __future__ import annotations

import pathlib
import re

import pytest

from app.services.rag.chunking import (
    extract_visible_text,
    split_web_sections,
    text_fragment,
)

_SAMPLE = pathlib.Path(__file__).parents[2] / "eval" / "sample_data" / "web"


def _blocks(visible) -> list[str]:
    return [visible.text[b.start : b.end] for b in visible.blocks]


def _browser_match(text: str, start: str, end: str | None) -> tuple[int, int] | None:
    """An independent model of how a browser resolves `#:~:text=start[,end]`:
    the first case-insensitive, whole-word occurrence of `start` (not crossing
    a block boundary, i.e. a newline here), then the first `end` after it."""

    def find(snippet: str, pos: int) -> re.Match | None:
        words = [re.escape(w) for w in snippet.split(" ")]
        pattern = r"(?<!\w)" + r"[ \t]+".join(words) + r"(?!\w)"
        return re.compile(pattern, re.IGNORECASE).search(text, pos)

    m = find(start, 0)
    if m is None:
        return None
    if end is None:
        return m.start(), m.end()
    e = find(end, m.end())
    return (m.start(), e.end()) if e else None


# ---------------------------------------------------------------------------
# Visible text
# ---------------------------------------------------------------------------


def test_invisible_elements_are_dropped():
    html = """<html><head><title>T</title><style>p{}</style></head><body>
      <header><nav>Menu</nav><h1>Banner</h1></header>
      <script>var x = 1;</script><noscript>Enable JS</noscript>
      <p>Visible</p><p hidden>Hidden attr</p>
      <p><span aria-hidden="true">&times;</span>Close</p>
      <!-- a comment --><template><p>Tpl</p></template>
      <footer>Foot</footer></body></html>"""
    assert _blocks(extract_visible_text(html)) == ["Visible", "Close"]


def test_screen_reader_only_text_is_dropped():
    html = (
        '<a class="sr-only sr-only-focusable" href="#m">Skip to main content</a>'
        '<p><a href="x">Syllabus<span class="sr-only"> (opens in new tab)</span></a></p>'
        '<p><span class="visually-hidden">Note:</span>Due Friday</p>'
    )
    assert _blocks(extract_visible_text(html)) == ["Syllabus", "Due Friday"]


def test_whitespace_collapses_and_br_and_blocks_split():
    html = "<p>  one\n\t two  <b>three</b></p><div>a<br>b</div><ul><li>x<li>y</ul>"
    visible = extract_visible_text(html)
    assert _blocks(visible) == ["one two three", "a", "b", "x", "y"]
    assert visible.text == "one two three\na\nb\nx\ny"


def test_inline_elements_do_not_split_words():
    visible = extract_visible_text(
        "<p>Late<strong>-policy</strong> and <a>slip</a> days</p>"
    )
    assert _blocks(visible) == ["Late-policy and slip days"]


def test_bytes_are_decoded_with_the_declared_charset():
    html = '<meta charset="windows-1252"><p>caf\xe9</p>'.encode("cp1252")
    assert _blocks(extract_visible_text(html)) == ["café"]


def test_headings_are_marked_by_level():
    visible = extract_visible_text("<h1>A</h1><p>x</p><h4>B</h4><h5>C</h5>")
    assert [
        (visible.text[b.start : b.end], b.heading_level) for b in visible.blocks
    ] == [
        ("A", 1),
        ("x", None),
        ("B", 4),
        ("C", None),  # h5/h6 are not split points (§8.3)
    ]


# ---------------------------------------------------------------------------
# Sections and section_path (§16: section_path format for web)
# ---------------------------------------------------------------------------


def test_section_path_format_and_nesting():
    html = """
      <p>Intro before any heading</p>
      <h1>Course   Policies</h1><p>p0</p>
      <h2>Late Policy &mdash;\n Slip <em>Days</em></h2><p>p1</p>
      <h3>Exceptions</h3><p>p2</p>
      <h2>Grading</h2><p>p3</p>
      <h4>Skipped level</h4><p>p4</p>
      <h1>Other</h1><p>p5</p>"""
    visible = extract_visible_text(html)
    sections = split_web_sections(visible)
    assert [s.section_path for s in sections] == [
        "",
        "Course Policies",
        "Course Policies > Late Policy — Slip Days",
        "Course Policies > Late Policy — Slip Days > Exceptions",
        "Course Policies > Grading",
        "Course Policies > Grading > Skipped level",
        "Other",
    ]


def test_section_text_is_exactly_the_visible_span():
    visible = extract_visible_text(
        "<h2>Late Policy</h2><p>Slip days.</p><p>More.</p><h2>Next</h2>"
    )
    first = split_web_sections(visible)[0]
    assert (
        visible.text[first.vis_start : first.vis_end]
        == "Late Policy\nSlip days.\nMore."
    )


def test_empty_heading_is_not_a_split_point():
    visible = extract_visible_text("<h2>A</h2><p>x</p><h2> </h2><p>y</p>")
    sections = split_web_sections(visible)
    assert [s.section_path for s in sections] == ["A"]
    assert visible.text[sections[0].vis_start : sections[0].vis_end] == "A\nx\ny"


def test_heading_only_sections_are_dropped():
    visible = extract_visible_text("<h2>Week 1</h2><h3>Tue</h3><p>x</p><h2>Week 2</h2>")
    sections = split_web_sections(visible)
    assert [s.section_path for s in sections] == ["Week 1 > Tue"]


def test_page_without_headings_is_one_section():
    visible = extract_visible_text("<p>a</p><p>b</p>")
    [section] = split_web_sections(visible)
    assert (section.section_path, section.vis_start, section.vis_end) == ("", 0, 3)


def test_empty_page_has_no_sections():
    assert split_web_sections(extract_visible_text("<script>x</script>")) == []


# ---------------------------------------------------------------------------
# Text Fragment snippets (§9.2)
# ---------------------------------------------------------------------------


def test_short_single_block_span_uses_the_whole_text():
    visible = extract_visible_text(
        "<p>Intro.</p><p>Slip days never move the cutoff.</p>"
    )
    start = visible.blocks[1].start
    frag = text_fragment(visible, start, visible.blocks[1].end)
    assert frag == ("Slip days never move the cutoff.", None)


def test_long_span_uses_six_words_at_each_end():
    body = " ".join(f"w{i}" for i in range(30))
    visible = extract_visible_text(f"<p>{body}</p>")
    frag = text_fragment(visible, 0, len(visible.text))
    assert frag == ("w0 w1 w2 w3 w4 w5", "w24 w25 w26 w27 w28 w29")


def test_snippets_stay_inside_one_block():
    visible = extract_visible_text(
        "<h2>Late Policy</h2><p>alpha beta gamma delta epsilon zeta eta theta</p>"
    )
    start, end = visible.blocks[0].start, visible.blocks[1].end
    assert text_fragment(visible, start, end) == (
        "Late Policy",
        "gamma delta epsilon zeta eta theta",
    )


def test_ambiguous_start_is_extended_until_unique():
    visible = extract_visible_text(
        "<p>Read the syllabus first and then stop</p>"
        "<p>Read the syllabus first and then do a lot of other useful things today ok</p>"
    )
    second = visible.blocks[1]
    start, end = text_fragment(visible, second.start, second.end)
    assert start == "Read the syllabus first and then do"
    assert _browser_match(visible.text, start, end) == (second.start, second.end)


def test_unresolvable_ambiguity_gives_no_fragment():
    visible = extract_visible_text("<p>Read: Syllabus</p><p>x</p><p>Read: Syllabus</p>")
    third = visible.blocks[2]
    assert text_fragment(visible, third.start, third.end) is None


def test_span_starting_mid_word_snaps_to_the_next_word():
    visible = extract_visible_text("<p>unbelievable results here today</p>")
    frag = text_fragment(visible, 2, len(visible.text))
    assert frag == ("results here today", None)


def test_ambiguous_end_is_detected():
    # The first "x y" after the start isn't the one ending our span.
    visible = extract_visible_text(
        "<p>a b c d e f g h</p><p>x y</p><p>m n o p q r s t</p><p>x y</p>"
    )
    start = visible.blocks[0].start
    end = visible.blocks[3].end
    # Start "a b c d e f" is unique, but the first "x y" after it is block 1,
    # and the end snippet can't grow past its one-block "x y".
    assert text_fragment(visible, start, end) is None


# ---------------------------------------------------------------------------
# The eval sample pages
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["syllabus.html", "schedule.html"])
def test_sample_pages_split_and_fragments_resolve(name):
    visible = extract_visible_text((_SAMPLE / name).read_bytes())
    assert "jquery" not in visible.text.lower()
    sections = split_web_sections(visible)
    assert len(sections) > 10

    resolved = 0
    for s in sections:
        span = visible.text[s.vis_start : s.vis_end]
        assert span == span.strip() and span
        frag = text_fragment(visible, s.vis_start, s.vis_end)
        if frag is not None:
            assert _browser_match(visible.text, *frag) == (s.vis_start, s.vis_end)
            resolved += 1
    # Fallbacks are allowed but must be the exception.
    assert resolved >= 0.9 * len(sections)


def test_sample_section_paths():
    syllabus = split_web_sections(
        extract_visible_text((_SAMPLE / "syllabus.html").read_bytes())
    )
    paths = [s.section_path for s in syllabus]
    assert "Syllabus > Common Questions" in paths
    assert "Syllabus > Computer & Tool Expectations" in paths

    schedule = split_web_sections(
        extract_visible_text((_SAMPLE / "schedule.html").read_bytes())
    )
    assert (
        "Course Schedule > Week 1 > Tue: Before Your First Class (September 3) (Sep 01)"
        in [s.section_path for s in schedule]
    )
