"""Citation checks shared by question generation and the interviewer's tools (workplan §4.2).

    get_lines(db, repo_id, path, start, end) -> list[str]          raises CitationError
    verify_citation(db, repo_id, path, start, end, symbol) -> bool

A citation is valid when the file exists in that repo, 1 <= start <= end <= line_count, and the
symbol's last name part (`api.routes.create_plan` -> `create_plan`) appears as an identifier
in those lines. "As an identifier" means a real NAME token: a mention inside a comment, a string
or a docstring does not count, and neither does a substring of a longer name (`plan` is not
found in `plan_week`). Python files are tokenized, and a Python file that doesn't tokenize
verifies nothing (graph symbols only come from Python that parses). Other files get a
best-effort scan that first blanks out comments and strings, multi-line ones included, with
the comment syntax of the file's language (`#` for Python, shell, YAML, ...; `//` and `/* */`
for JS, TS, Java, C, Go, ...; both when the extension is unknown).

verify_citation reads only (id, path, sha256) per call. What it needs from the text (the
identifiers on each line and the line count) is cached by (repo_files.id, sha256), so repeated
checks on one file send no file content and re-split nothing, and the cache never holds source
text. `sha256` must be the hash of the stored content (B-4 stores it that way).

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
import threading
import tokenize
from collections import OrderedDict
from dataclasses import dataclass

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
    norm = _normalize_path(path)
    if name is None or norm is None:
        return False
    row = db.execute(
        select(RepoFile.id, RepoFile.path, RepoFile.sha256).where(
            RepoFile.repo_id == repo_id, RepoFile.path == norm
        )
    ).first()
    if row is None:
        return False
    index = _file_index(db, row.id, row.path, row.sha256)
    try:
        _check_range(start, end, index.line_count, row.path)
    except CitationError:
        return False
    if index.names is None:  # Python that doesn't tokenize
        return False
    cited = range(start, end + 1)
    if name == "__main__" and index.is_python:
        # F4: a `if __name__ == "__main__":` block is the symbol `<module>.__main__`; its name
        # only ever appears as a string, so look for the guard itself.
        return any("__name__" in index.names.get(n, ()) for n in cited) and any(
            n in index.main_lines for n in cited
        )
    return any(name in index.names.get(n, ()) for n in cited)


@dataclass(frozen=True)
class _FileIndex:
    line_count: int
    is_python: bool
    # identifiers per line; None = Python that doesn't tokenize
    names: dict[int, frozenset[str]] | None
    main_lines: frozenset[int]  # lines with a "__main__" string (Python only)


_INDEX_SIZE = 256
_index_cache: OrderedDict[tuple[int, str], _FileIndex] = OrderedDict()
_index_lock = threading.Lock()


def clear_cache() -> None:
    with _index_lock:
        _index_cache.clear()


def _file_index(db: Session, file_id: int, path: str, sha256: str) -> _FileIndex:
    key = (file_id, sha256)
    with _index_lock:
        hit = _index_cache.get(key)
        if hit is not None:
            _index_cache.move_to_end(key)
            return hit
    content = db.scalar(select(RepoFile.content).where(RepoFile.id == file_id))
    index = _build_index(path, content or "")
    with _index_lock:
        _index_cache[key] = index
        while len(_index_cache) > _INDEX_SIZE:
            _index_cache.popitem(last=False)
    return index


def _build_index(path: str, content: str) -> _FileIndex:
    line_count = len(split_lines(content))
    # Only Python is tokenized: other languages (JS's `//` comments, say) can tokenize as
    # Python without error and would be misread.
    if path.endswith((".py", ".pyi")):
        names = _python_names_by_line(content)
        mains = _main_strings(content) if names is not None else frozenset()
        return _FileIndex(line_count, True, names, mains)
    return _FileIndex(line_count, False, _fallback_names_by_line(path, content), frozenset())


def _last_name_part(symbol: str) -> str | None:
    if not isinstance(symbol, str):
        return None
    part = symbol.strip().removesuffix("()").rsplit(".", 1)[-1].strip()
    if not part.isidentifier() or keyword.iskeyword(part):
        return None
    return part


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


def _main_strings(content: str) -> frozenset[int]:
    found = set()
    for tok in tokenize.generate_tokens(io.StringIO(_as_newlines(content)).readline):
        if tok.type == tokenize.STRING and tok.string.strip("'\"") == "__main__":
            found.add(tok.start[0])
    return frozenset(found)


def _as_newlines(content: str) -> str:
    # tokenize counts a lone \r as part of a line; normalise so its line numbers match ours.
    return _LINE_BREAK.sub("\n", content)


HASH_COMMENTS = {"py", "pyi", "sh", "bash", "zsh", "rb", "pl", "r", "yaml", "yml", "toml", "cfg",
                 "ini", "conf", "mk", "dockerfile", "ps1", "jl", "ex", "exs", "nim"}  # fmt: skip
SLASH_COMMENTS = {"js", "jsx", "mjs", "cjs", "ts", "tsx", "java", "kt", "kts", "scala", "c", "h",
                  "cc", "cpp", "cxx", "hpp", "cs", "go", "rs", "swift", "dart", "css", "scss",
                  "less", "groovy", "gradle"}  # fmt: skip
_IDENTIFIER = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*")


def _comment_styles(path: str) -> tuple[bool, bool]:
    """(hash comments, slash comments) for a file, from its extension; both when unknown."""
    base = path.rsplit("/", 1)[-1].lower()
    ext = base.rsplit(".", 1)[-1] if "." in base else base
    if ext in HASH_COMMENTS:
        return True, False
    if ext in SLASH_COMMENTS:
        return False, True
    return True, True  # unknown (or PHP, which has both)


def _blank_comments_and_strings(content: str, hash_c: bool, slash_c: bool) -> str:
    """Replace comments and string literals (multi-line ones too) by spaces, keeping line breaks,
    so the identifiers left are code and line numbers don't move."""
    text = _as_newlines(content)
    out = list(text)
    i, n = 0, len(text)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        c = text[i]
        two, three = text[i:i + 2], text[i:i + 3]
        if (hash_c and c == "#") or (slash_c and two == "//"):
            j = text.find("\n", i)
            j = n if j == -1 else j
            blank(i, j)
            i = j
        elif slash_c and two == "/*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            blank(i, j)
            i = j
        elif three in ('"""', "'''"):
            j = text.find(three, i + 3)
            j = n if j == -1 else j + 3
            blank(i, j)
            i = j
        elif c in "\"'`":
            j = i + 1
            while j < n and text[j] != c and (c == "`" or text[j] != "\n"):
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            blank(i, j)
            i = j
        else:
            i += 1
    return "".join(out)


def _fallback_names_by_line(path: str, content: str) -> dict[int, frozenset[str]]:
    code = _blank_comments_and_strings(content, *_comment_styles(path))
    return {n: frozenset(_IDENTIFIER.findall(line))
            for n, line in enumerate(code.split("\n"), 1) if line.strip()}  # fmt: skip
