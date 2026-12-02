"""
Server-rendered views of a snapshot file (docs/design-rag.md §9.4).

- `text` (uploaded HTML): the page's visible text, the same extraction used for
  chunking, HTML-escaped as headings and paragraphs. No uploaded markup reaches
  the browser, and the Text Fragment snippets match it by construction.
- `lines` (markdown): every source line escaped and numbered as `<span id="L{n}">`,
  with the cited range highlighted on the server. Real anchors, no JavaScript.
- `pdf`: the original bytes, inline, served whole (`Accept-Ranges: none`; a
  `Range` header still gets 200 with the full body), opened with `#page={n}`.

All responses send `nosniff`, `Referrer-Policy: no-referrer` and `no-store`.
The two HTML views run under CSP `sandbox` with no scripts. The PDF gets no
sandbox, which we believe would stop Chrome's built-in viewer [VERIFY M3].
"""

from __future__ import annotations

from html import escape
from urllib.parse import quote

from fastapi import Response

from .chunking import decode_text, extract_visible_text
from .ingestion import content_type_charset

_COMMON_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "private, no-store",
}
_HTML_CSP = "sandbox; default-src 'none'; style-src 'unsafe-inline'"

_STYLE = """
body { margin: 0; font: 15px/1.6 system-ui, -apple-system, sans-serif; color: #1e293b; background: #fff; }
header { position: sticky; top: 0; padding: 10px 20px; background: #f1f5f9; border-bottom: 1px solid #cbd5e1;
         font-size: 13px; color: #475569; }
main { max-width: 820px; margin: 0 auto; padding: 16px 20px 48px; }
h1, h2, h3, h4 { line-height: 1.3; margin: 1.2em 0 0.4em; }
p { margin: 0.5em 0; }
pre { margin: 0; font: 13px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace; }
.line { display: block; padding: 0 20px 0 0; white-space: pre-wrap; }
.line::before { content: attr(data-n); display: inline-block; width: 4.5em; margin-right: 1em; padding-right: 0.5em;
                text-align: right; color: #94a3b8; border-right: 1px solid #e2e8f0; user-select: none; }
.hl { background: #fef3c7; }
.hl::before { color: #92400e; font-weight: 600; }
:target { outline: 2px solid #f59e0b; }
"""


def _html(title: str, header: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>'
        f"<style>{_STYLE}</style></head><body><header>{header}</header>{body}</body></html>"
    )


def _html_response(content: str) -> Response:
    return Response(
        content,
        media_type="text/html; charset=utf-8",
        headers={**_COMMON_HEADERS, "Content-Security-Policy": _HTML_CSP},
    )


def render_text(path: str, data: bytes, content_type: str) -> Response:
    visible = extract_visible_text(data, content_type_charset(content_type))
    parts = []
    for block in visible.blocks:
        text = escape(visible.text[block.start : block.end])
        tag = f"h{block.heading_level}" if block.heading_level else "p"
        parts.append(f"<{tag}>{text}</{tag}>")
    header = f"{escape(path)} · text as given to the assistant"
    return _html_response(_html(path, header, f"<main>{''.join(parts)}</main>"))


def render_lines(path: str, data: bytes, lines: tuple[int, int] | None) -> Response:
    source = decode_text(data).split("\n")
    first, last = lines if lines else (0, -1)
    rows = []
    for n, line in enumerate(source, start=1):
        cls = "line hl" if first <= n <= last else "line"
        rows.append(
            f'<span id="L{n}" class="{cls}" data-n="{n}">{escape(line) or " "}</span>'
        )
    where = f" · lines {first}–{last}" if lines else ""
    header = f"{escape(path)}{escape(where)}"
    return _html_response(_html(path, header, f"<pre>{''.join(rows)}</pre>"))


def render_pdf(path: str, data: bytes) -> Response:
    filename = path.rsplit("/", 1)[-1] or "document.pdf"
    return Response(
        data,
        media_type="application/pdf",
        headers={
            **_COMMON_HEADERS,
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}",
            "Accept-Ranges": "none",
        },
    )


def render_original(path: str, data: bytes, content_type: str) -> Response:
    """Staff only (§9.4): the uploaded HTML as-is, under a CSP sandbox with no
    scripts, no network fetches and no same-origin access."""
    media = (
        content_type if content_type.lower().startswith("text/html") else "text/html"
    )
    return Response(
        data,
        media_type=media,
        headers={
            **_COMMON_HEADERS,
            "Content-Security-Policy": "sandbox; default-src 'none'",
        },
    )


def render(
    view: str, path: str, data: bytes, content_type: str, *, lines=None
) -> Response:
    if view == "text":
        return render_text(path, data, content_type)
    if view == "lines":
        return render_lines(path, data, tuple(lines) if lines else None)
    if view == "pdf":
        return render_pdf(path, data)
    if view == "original":
        return render_original(path, data, content_type)
    raise ValueError(f"unknown view {view!r}")
