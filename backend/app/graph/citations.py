"""Citation checks shared by question generation and the interviewer's tools (workplan §4.2).

    get_lines(db, repo_id, path, start, end) -> list[str]          raises CitationError
    verify_citation(db, repo_id, path, start, end, symbol) -> bool

A citation is valid when the file exists in that repo, 1 <= start <= end <= line_count, and the
symbol's last name part (`api.routes.create_plan` -> `create_plan`) appears as an identifier
in those lines. "As an identifier" means a real NAME token: a mention inside a comment, a string
or a docstring does not count, and neither does a substring of a longer name (`plan` is not
found in `plan_week`). Python files are tokenized; other files, and Python that doesn't
tokenize, get a best-effort scan that drops one-line strings and `#` / `//` comments.

Lines are 1-based and split the way Python's `ast` counts them (\\n, \\r\\n or \\r), so a
symbol's `start_line`/`end_line` from the graph extractor cite the same text. The worker (B-4)
stores `repo_files.line_count = len(split_lines(content))`.

Everything here reads `repo_files.content`, which is already scrubbed, and is scoped by
`repo_id`. Callers must have checked that the repo belongs to the user (`get_owned_repo`).
"""

import io
import keyword
import posixpath
import re
import tokenize
from functools import lru_cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import RepoFile

_LINE_BREAK = re.compile(r"\r\n|\r|\n")


class CitationError(ValueError):
    """A citation that can't be resolved. `code` is a stable snake_case reason."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def split_lines(content: str) -> list[str]:
    """Split like `ast` line numbers do. A trailing line break does not start a new line."""
    lines = _LINE_BREAK.split(content)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _normalize_path(path: str) -> str | None:
    if not isinstance(path, str) or not path.strip():
        return None
    norm = posixpath.normpath(path.strip().replace("\\", "/"))
    if norm.startswith("/") or norm == ".." or norm.startswith("../"):
        return None
    return norm


def _load_file(db: Session, repo_id: int, path: str) -> RepoFile:
    norm = _normalize_path(path)
    file = None
    if norm is not None:
        file = db.scalar(
            select(RepoFile).where(RepoFile.repo_id == repo_id, RepoFile.path == norm)
        )
    if file is None:
        raise CitationError("file_not_found", f"No file {path!r} in this repo.")
    return file


def _check_range(start: int, end: int, line_count: int, path: str) -> None:
    for value in (start, end):
        if isinstance(value, bool) or not isinstance(value, int):
            raise CitationError("bad_range", "Line numbers must be integers.")
    if start > end:
        raise CitationError("bad_range", f"start {start} is after end {end}.")
    if start < 1 or end > line_count:
        raise CitationError(
            "out_of_range", f"Lines {start}-{end} are outside {path} (1-{line_count})."
        )


def get_lines(db: Session, repo_id: int, path: str, start: int, end: int) -> list[str]:
    """Return lines start..end (inclusive, 1-based) of a repo file, without line breaks."""
    file = _load_file(db, repo_id, path)
    lines = split_lines(file.content)
    _check_range(start, end, len(lines), file.path)
    return lines[start - 1 : end]


def verify_citation(
    db: Session, repo_id: int, path: str, start: int, end: int, symbol: str
) -> bool:
    """True if the cited lines exist and contain the symbol's last name part as an identifier."""
    name = _last_name_part(symbol)
    if name is None:
        return False
    try:
        file = _load_file(db, repo_id, path)
        lines = split_lines(file.content)
        _check_range(start, end, len(lines), file.path)
    except CitationError:
        return False

    # Only Python is tokenized: other languages (JS's `//` comments, say) can tokenize as
    # Python without error and would be misread.
    is_python = file.path.endswith((".py", ".pyi"))
    names = _python_names_by_line(file.content) if is_python else None
    if names is None:  # not Python, or doesn't tokenize: best-effort scan of the cited lines
        return _fallback_contains(lines[start - 1 : end], name)
    if name == "__main__":
        # F4: a `if __name__ == "__main__":` block is the symbol `<module>.__main__`; its name
        # only ever appears as a string, so look for the guard itself.
        return any("__name__" in names.get(n, ()) for n in range(start, end + 1)) and any(
            "__main__" in _main_strings(file.content).get(n, ()) for n in range(start, end + 1)
        )
    return any(name in names.get(n, ()) for n in range(start, end + 1))


def _last_name_part(symbol: str) -> str | None:
    if not isinstance(symbol, str):
        return None
    part = symbol.strip().removesuffix("()").rsplit(".", 1)[-1].strip()
    if not part.isidentifier() or keyword.iskeyword(part):
        return None
    return part


@lru_cache(maxsize=128)
def _python_names_by_line(content: str) -> dict[int, frozenset[str]] | None:
    """NAME tokens per line, or None if the file doesn't tokenize as Python."""
    found: dict[int, set[str]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(_as_newlines(content)).readline):
            if tok.type == tokenize.NAME:
                found.setdefault(tok.start[0], set()).add(tok.string)
    except (tokenize.TokenError, SyntaxError):
        return None
    return {line: frozenset(names) for line, names in found.items()}


@lru_cache(maxsize=128)
def _main_strings(content: str) -> dict[int, frozenset[str]]:
    found: dict[int, set[str]] = {}
    for tok in tokenize.generate_tokens(io.StringIO(_as_newlines(content)).readline):
        if tok.type == tokenize.STRING and tok.string.strip("'\"") == "__main__":
            found.setdefault(tok.start[0], set()).add("__main__")
    return {line: frozenset(v) for line, v in found.items()}


def _as_newlines(content: str) -> str:
    # tokenize counts a lone \r as part of a line; normalise so its line numbers match ours.
    return _LINE_BREAK.sub("\n", content)


_STRING_LITERAL = re.compile(r"""("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`)""")
_LINE_COMMENT = re.compile(r"(#|//).*$")


def _fallback_contains(lines: list[str], name: str) -> bool:
    """For files that aren't valid Python: drop one-line strings and #, // comments, then
    match the name on identifier boundaries."""
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
    for line in lines:
        code = _LINE_COMMENT.sub("", _STRING_LITERAL.sub('""', line))
        if pattern.search(code):
            return True
    return False
