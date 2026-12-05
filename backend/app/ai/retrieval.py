"""Code retrieval for the model stages: what repo text a naming or question call may see.

A call is grounded in a handful of symbols' own lines plus their direct graph neighbours, never
the whole repo (spec: AI pipeline, "Retrieval"). Each batch loads the files it needs with one
query and splits each file once (``FileTexts``), instead of calling ``get_lines`` per symbol.
Lines are split with ``app.graph.citations.split_lines``, so they match the line numbers that
``get_lines`` and ``verify_citation`` use.
"""

from __future__ import annotations

import io
import re
import tokenize
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.graph.citations import split_lines
from app.models import EntryKind, RepoFile, Symbol

# Shortest comment, docstring line or spec line worth checking for echoes. Shorter ones (lint and
# type markers, one-word lines) match too much.
MIN_ECHO_CHARS = 12


@dataclass
class _Text:
    path: str
    lines: list[str]
    quoted: dict[int, list[str]] | None = None  # comments and docstring lines, on first use


class FileTexts:
    """Scrubbed text of some files of one repo, loaded in one query and split once."""

    def __init__(self, db: Session, repo_id: int, file_ids: Iterable[int]) -> None:
        ids = sorted(set(file_ids))
        self._files: dict[int, _Text] = {}
        if ids:
            rows = db.execute(
                select(RepoFile.id, RepoFile.path, RepoFile.content).where(
                    RepoFile.repo_id == repo_id, RepoFile.id.in_(ids)
                )
            )
            for row in rows:
                self._files[row.id] = _Text(row.path, split_lines(row.content or ""))

    def path(self, file_id: int) -> str | None:
        text = self._files.get(file_id)
        return text.path if text else None

    def lines(self, file_id: int, start: int, end: int) -> list[str] | None:
        """Lines start..end (1-based, inclusive), or None if the file or range is not there."""
        text = self._files.get(file_id)
        if text is None or start < 1 or end < start or end > len(text.lines):
            return None
        return text.lines[start - 1 : end]

    def code(self, sym: Symbol, max_lines: int) -> str | None:
        """The symbol's own lines, cut to ``max_lines``; None if they can't be read."""
        end = min(sym.end_line, sym.start_line + max_lines - 1)
        lines = self.lines(sym.file_id, sym.start_line, end)
        return None if lines is None else "\n".join(lines)

    def quoted_text_in(self, file_id: int, start: int, end: int) -> set[str]:
        """Normalized comment and docstring text on lines start..end (see ``normalize``), each
        at least ``MIN_ECHO_CHARS`` long: text a stored question must not repeat."""
        text = self._files.get(file_id)
        if text is None:
            return set()
        if text.quoted is None:
            text.quoted = _quoted_by_line(text.lines)
        found = set()
        for n in range(start, end + 1):
            found.update(t for t in text.quoted.get(n, ()) if len(t) >= MIN_ECHO_CHARS)
        return found


def normalize(text: str) -> str:
    """Lower case, with every run of non-alphanumerics made one space, for echo checks."""
    return " ".join(re.split(r"[^a-z0-9]+", text.lower())).strip()


def spec_lines(spec: str | None) -> set[str]:
    """Normalized lines of the assignment spec, each at least ``MIN_ECHO_CHARS`` long."""
    if not spec:
        return set()
    return {n for line in spec.splitlines() if len(n := normalize(line)) >= MIN_ECHO_CHARS}


def echoes_repo_text(question_text: str, quoted: set[str]) -> bool:
    """True if the question repeats one of the given (normalized) comments, docstring lines or
    spec lines."""
    q = f" {normalize(question_text)} "
    return any(f" {c} " in q for c in quoted)


# A statement that is only a string literal (a docstring, or a bare string used as one) follows
# one of these tokens.
_STATEMENT_START = {tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENCODING}
_STRING_QUOTES = re.compile(r"^[rRbBuU]*(\"\"\"|'''|\"|')|(\"\"\"|'''|\"|')$")


def _quoted_by_line(lines: list[str]) -> dict[int, list[str]]:
    """Normalized comment and docstring text per line. Python tokens when the file tokenizes,
    else a scan for ``#`` that ignores quoting (good enough for an echo check; graph files are
    Python). A multi-line docstring gives one entry per line it spans."""
    found: dict[int, list[str]] = {}

    def add(line_no: int, raw: str) -> None:
        if body := normalize(raw):
            found.setdefault(line_no, []).append(body)

    try:
        source = io.StringIO("\n".join(lines) + "\n")
        prev = tokenize.ENCODING
        for tok in tokenize.generate_tokens(source.readline):
            if tok.type == tokenize.COMMENT:
                add(tok.start[0], tok.string.lstrip("#"))
            elif tok.type == tokenize.STRING and prev in _STATEMENT_START:
                body = _STRING_QUOTES.sub("", tok.string)
                for i, part in enumerate(body.split("\n")):
                    add(tok.start[0] + i, part)
            if tok.type not in (tokenize.NL, tokenize.COMMENT):
                prev = tok.type
    except (tokenize.TokenError, SyntaxError):
        found = {}
        for n, line in enumerate(lines, 1):
            if "#" in line:
                add(n, line.split("#", 1)[1])
    return found


# --- entry-point labels ----------------------------------------------------------------------

_ROUTE_DECORATOR = re.compile(
    r"@[\w.]+\.(get|post|put|patch|delete|route)\(\s*[rbuf]*(['\"])(.*?)\2", re.S | re.I
)
_FLASK_METHODS = re.compile(r"methods\s*=\s*[\[(]\s*['\"](\w+)", re.I)
_DECORATOR_LOOKBACK = 15


def entry_label(sym: Symbol, texts: FileTexts) -> str:
    """Human label of an entry point, as the features API shows it: "POST /plan" for a route,
    "__main__ <path>" for a __main__ block, the command name for a CLI command.

    The label is not stored in the database, so a route's label is read back from the
    decorators above its ``def`` line. The path is the decorator's own path, without any
    router prefix. Falls back to the symbol's last name part.
    """
    path = texts.path(sym.file_id) or ""
    short = sym.qualname.rsplit(".", 1)[-1]
    if sym.entry_kind == EntryKind.main:
        return f"__main__ {path}"
    if sym.entry_kind != EntryKind.route:
        return short
    first = max(1, sym.start_line - _DECORATOR_LOOKBACK)
    above = texts.lines(sym.file_id, first, sym.start_line - 1) if sym.start_line > 1 else []
    block: list[str] = []
    for line in reversed(above or []):
        stripped = line.strip()
        if not stripped or stripped.startswith(("def ", "async def ", "class ", "return")):
            break
        block.insert(0, line)
    decorators = "\n".join(block)
    matches = list(_ROUTE_DECORATOR.finditer(decorators))
    if not matches:
        return short
    match = matches[-1]
    method = match.group(1).upper()
    if method == "ROUTE":  # Flask: @app.route("/x", methods=["POST"])
        rest = decorators[match.end() :].split("\n@", 1)[0]
        flask = _FLASK_METHODS.search(rest)
        method = flask.group(1).upper() if flask else "GET"
    return f"{method} {match.group(3) or '/'}"
