"""Secret scrub (B-4): runs before any content is stored or sent to the model (spec AI pipeline).

* File-name rules (spec): `.env*`, `*.pem`, `id_rsa*`, `*.key`, matched case-insensitively
  (`.ENV`, `PROD.KEY`). The whole file is replaced by one line, `[REDACTED:<rule>]`, and counts
  as one redaction.
* Every other text file is scanned with `detect-secrets` (its normal plugins). Its filters that
  skip whole files by name (lock files, swagger files, "non-text" extensions such as .svg) or let
  the uploader opt a line out (`pragma: allowlist secret`) are turned off; the heuristics that
  drop obvious non-secrets (UUIDs, templated or `$`-prefixed values, ...) stay on.
* Each finding's value is replaced in place by `[REDACTED:<type>]`, e.g. `[REDACTED:AWS Access
  Key]`, on *every* line it appears: detect-secrets reports a repeated secret only once per file.
  A value of 8+ characters is redacted anywhere; a shorter one (a short password) only where it
  is quoted or follows `=` / `:`, so ordinary words elsewhere are left alone.
* For pattern detectors whose reported value is only part of the secret (detect-secrets reports
  just `ghp` for a GitHub token), every pattern match containing the value is redacted.
* In a Python file, a copy of a value that is part of a name in the code (an import, a `def`, a
  call) is left alone: replacing it would break parsing, and a name is not where a secret leaks.
  Copies in strings and comments are still redacted. If the reported line has no other copy, the
  line falls back to the detector match and then to the whole line, as for any file.
* Private keys are found by their own markers, every block in the file. In a block, the BEGIN line
  is redacted from the marker on, the END line up to the end of its marker, and the lines between
  in full. A BEGIN with no END (a header kept as a constant) redacts the marker and any key-body
  lines right after it, nothing more.
* PuTTY keys (`PuTTY-User-Key-File-<n>:`): the marker, the `Private-Lines: <n>` body that follows
  and the `Private-MAC` value are redacted. The public lines, comment and encryption name stay.
  The key's lines may also be escaped newlines (`\\n`) inside one string, as in a Python or JSON
  value kept on a single line.

Code stays parseable: only values are replaced (a keyword secret keeps its quotes), the text
around a key marker is kept, and a line that must go whole keeps its indentation. Line numbers
never change, so graph line ranges and question citations into scrubbed files stay correct. Line
endings are normalized to `\\n` (split the same way as `app.graph.citations.split_lines`).

The report (`ScrubResult.findings`) holds line numbers and types only, never a secret value.
"""

from __future__ import annotations

import io
import os
import re
import tempfile
import tokenize
from dataclasses import dataclass, field
from fnmatch import fnmatchcase

from detect_secrets import SecretsCollection
from detect_secrets.core.plugins.util import get_mapping_from_secret_type_to_class
from detect_secrets.plugins.base import RegexBasedDetector
from detect_secrets.settings import default_settings, get_settings

from app.graph.citations import split_lines

FILENAME_RULES = [  # (pattern on the file's base name, label)
    (".env*", "env file"),
    ("*.pem", "pem file"),
    ("id_rsa*", "ssh key file"),
    ("*.key", "key file"),
]
PRIVATE_KEY = "Private Key"
SECRET_KEYWORD = "Secret Keyword"
MAX_KEY_BLOCK_LINES = 200
MIN_VALUE_LEN = 8
# Filters that skip a whole file by its name, or let the uploader exempt a line.
DISABLED_FILTERS = (
    "detect_secrets.filters.allowlist.is_line_allowlisted",
    "detect_secrets.filters.heuristic.is_lock_file",
    "detect_secrets.filters.heuristic.is_non_text_file",
    "detect_secrets.filters.heuristic.is_swagger_file",
)
KEY_BEGIN = re.compile(r"-{4,5} ?BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)? ?-{4,5}")
KEY_END = re.compile(r"-{4,5} ?END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)? ?-{4,5}")
KEY_BODY = re.compile(r"""^\s*["']?[A-Za-z0-9+/=]{16,}["']?,?\s*$""")
BASE64_RUN = re.compile(r"[A-Za-z0-9+/=]{16,}")
PUTTY_BEGIN = re.compile(r"PuTTY-User-Key-File-\d+:")
PUTTY_PRIVATE_LINES = re.compile(r"Private-Lines:\s*(\d+)")
PUTTY_MAC = re.compile(r"Private-MAC:\s*([0-9A-Fa-f]+)")
ESCAPED_NEWLINE = re.compile(r"\\r\\n|\\n|\\r")
PYTHON_SUFFIXES = (".py", ".pyi")


@dataclass
class ScrubResult:
    content: str
    redaction_count: int
    findings: list[tuple[int, str]] = field(default_factory=list)  # (line, type); no values


def filename_rule(path: str) -> str | None:
    base = path.rsplit("/", 1)[-1].lower()
    return next((label for pattern, label in FILENAME_RULES if fnmatchcase(base, pattern)), None)


def scrub_files(files: dict[str, str]) -> dict[str, ScrubResult]:
    """Scrub many text files with one detect-secrets setup. `{path: text}` in, results out."""
    results: dict[str, ScrubResult] = {}
    with default_settings(), tempfile.TemporaryDirectory(prefix="viva-scrub-") as tmp:
        get_settings().disable_filters(*DISABLED_FILTERS)
        plugins = _plugins()
        for i, (path, text) in enumerate(files.items()):
            rule = filename_rule(path)
            if rule:
                results[path] = ScrubResult(f"[REDACTED:{rule}]\n", 1, [(1, rule)])
                continue
            # Same base name, so detect-secrets' file-type rules apply; own folder per file.
            folder = os.path.join(tmp, str(i))
            os.mkdir(folder)
            on_disk = os.path.join(folder, path.rsplit("/", 1)[-1])
            with open(on_disk, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
            collection = SecretsCollection()
            collection.scan_file(on_disk)
            found = [(s.line_number, s.type, s.secret_value)
                     for f in collection.files for s in collection[f]]  # fmt: skip
            os.remove(on_disk)
            results[path] = _redact(text, found, plugins, path.lower().endswith(PYTHON_SUFFIXES))
    return results


def scrub_file(path: str, text: str) -> ScrubResult:
    return scrub_files({path: text})[path]


def _plugins() -> dict[str, list[re.Pattern]]:
    """Secret type -> the detector's regexes, for pattern-based detectors."""
    out: dict[str, list[re.Pattern]] = {}
    for secret_type, cls in get_mapping_from_secret_type_to_class().items():
        if issubclass(cls, RegexBasedDetector):
            out[secret_type] = list(cls().denylist)
    return out


def _value_spans(line: str, value: str, short: bool) -> list[tuple[int, int]]:
    """Every occurrence of `value` in `line`. A short value counts only where it is quoted or
    follows `=` / `:` (an assignment), so a common word elsewhere is not redacted."""
    if short:
        v = re.escape(value)
        pat = re.compile(rf"""(?:(["']){v}\1)|(?:[=:]\s*{v}(?!\w))""")
        out = []
        for m in pat.finditer(line):
            at = m.start() + m.group(0).index(value)
            out.append((at, at + len(value)))
        return out
    out, start = [], line.find(value)
    while start != -1:
        out.append((start, start + len(value)))
        start = line.find(value, start + 1)
    return out


def _pattern_spans(
    line: str, regexes: list[re.Pattern], value: str | None
) -> list[tuple[int, int]]:
    """Whole detector matches containing `value` (for values that are only part of the secret)."""
    return [m.span(0) for regex in regexes for m in regex.finditer(line)
            if value is None or value in m.group(0)]  # fmt: skip


def _body_spans(line: str) -> list[tuple[int, int]]:
    """A key-body line: all of it, or only its base64 runs when it holds quotes (a key written as
    concatenated string literals), so the code around the key still parses."""
    if '"' in line or "'" in line:
        runs = [m.span(0) for m in BASE64_RUN.finditer(line)]
        if runs:
            return runs
    return [(0, len(line))]


def _segments(line: str, start: int = 0) -> list[tuple[int, int]]:
    """`line[start:]` split at escaped newlines (`\\n`, `\\r\\n`, `\\r` written in a string), so a
    key kept on one line as a single string reads like the key's own lines."""
    out, pos = [], start
    for m in ESCAPED_NEWLINE.finditer(line, start):
        out.append((pos, m.start()))
        pos = m.end()
    out.append((pos, len(line)))
    return out


def _segment_body_spans(line: str, a: int, b: int) -> list[tuple[int, int]]:
    """A key-body segment: only its base64 runs when it holds quotes (or is part of a longer line),
    otherwise all of it."""
    part = line[a:b]
    if (a, b) != (0, len(line)) or '"' in part or "'" in part:
        runs = [(a + x, a + y) for x, y in (m.span(0) for m in BASE64_RUN.finditer(part))]
        return runs or [(a, b)]
    return [(a, b)]


def _putty_block(lines: list[str], n: int, m: re.Match) -> tuple[dict, int]:
    """A PuTTY key starting on line index `n`: its marker, the `Private-Lines` body and the
    `Private-MAC` value. The key's lines may be real lines, escaped newlines inside one string,
    or both. Returns ({line number: spans}, last line number of the block)."""
    spans: dict[int, list[tuple[int, int]]] = {n + 1: [m.span(0)]}
    last = n + 1
    body_left = 0
    for k in range(n, min(len(lines), n + 1 + MAX_KEY_BLOCK_LINES)):
        line = lines[k]
        for a, b in _segments(line, m.end() if k == n else 0):
            part = line[a:b]
            if not any(c.isalnum() for c in part):
                continue  # a closing quote or comma after an escaped newline is not a key line
            if body_left:
                spans.setdefault(k + 1, []).extend(_segment_body_spans(line, a, b))
                body_left -= 1
                last = k + 1
                continue
            if KEY_BEGIN.search(part) or PUTTY_BEGIN.search(part):
                return spans, last  # the next key starts
            mac = PUTTY_MAC.search(part)
            if mac:
                spans.setdefault(k + 1, []).append((a + mac.start(1), a + mac.end(1)))
                return spans, k + 1
            count = PUTTY_PRIVATE_LINES.search(part)
            if count:
                body_left = int(count.group(1))
                last = k + 1
    return spans, last


def _key_blocks(lines: list[str]) -> list[tuple[int, dict[int, list[tuple[int, int]]]]]:
    """Every private-key block as (BEGIN line number, {line number: [(start, end) to redact]}).
    Only the BEGIN/END markers and the key body between them are redacted."""
    blocks = []
    n = 0
    while n < len(lines):
        m = KEY_BEGIN.search(lines[n])
        if not m:
            putty = PUTTY_BEGIN.search(lines[n])
            if putty:
                spans, last = _putty_block(lines, n, putty)
                blocks.append((n + 1, spans))
                n = last
            else:
                n += 1
            continue
        begin_no, spans = n + 1, {}
        end_same = KEY_END.search(lines[n], m.end())
        if end_same:
            spans[begin_no] = [(m.start(), end_same.end())]
            blocks.append((begin_no, spans))
            n += 1
            continue
        end_no = None
        for k in range(n + 1, min(len(lines), n + 1 + MAX_KEY_BLOCK_LINES)):
            if KEY_BEGIN.search(lines[k]):
                break  # another block starts first: this one has no END
            if KEY_END.search(lines[k]):
                end_no = k + 1
                break
        spans[begin_no] = [(m.start(), m.end())]
        if end_no:
            for k in range(begin_no + 1, end_no):
                spans[k] = _body_spans(lines[k - 1])
            e = KEY_END.search(lines[end_no - 1])
            spans[end_no] = [(e.start(), e.end())]
            last = end_no
        else:  # header only: redact what looks like key body right after it, nothing more
            last = begin_no
            while last < len(lines) and KEY_BODY.match(lines[last]):
                last += 1
                spans[last] = _body_spans(lines[last - 1])
        blocks.append((begin_no, spans))
        n = last
    return blocks


def _name_spans(lines: list[str]) -> dict[int, list[tuple[int, int]]]:
    """Python names (identifiers and keywords) by line number, from the tokenizer. Strings and
    comments are other token types, so a secret there is not covered. Source the tokenizer
    can't finish keeps the names found before the error."""
    out: dict[int, list[tuple[int, int]]] = {}
    tokens = tokenize.generate_tokens(io.StringIO("\n".join(lines) + "\n").readline)
    try:
        for tok in tokens:
            if tok.type == tokenize.NAME and tok.start[0] == tok.end[0]:
                out.setdefault(tok.start[0], []).append((tok.start[1], tok.end[1]))
    except (tokenize.TokenError, SyntaxError):
        pass
    return out


def _redact(
    text: str, found: list[tuple[int, str, str | None]], plugins, is_python: bool = False
) -> ScrubResult:
    lines = split_lines(text)
    names = _name_spans(lines) if is_python else {}
    ends_with_newline = text.endswith(("\n", "\r"))
    redactions: set[tuple[int, str]] = set()
    findings: set[tuple[int, str]] = set()
    spans_by_line: dict[int, list[tuple[int, int, str]]] = {}

    def add(line_no: int, a: int, b: int, secret_type: str) -> None:
        if line_no in key_lines and secret_type != PRIVATE_KEY:
            return  # already inside a key block
        line = lines[line_no - 1]
        if a == 0 and b == len(line):  # whole line: keep its indentation
            a = len(line) - len(line.lstrip())
        spans_by_line.setdefault(line_no, []).append((a, b, secret_type))
        findings.add((line_no, secret_type))

    key_lines: set[int] = set()
    for begin_no, spans in _key_blocks(lines):
        redactions.add((begin_no, PRIVATE_KEY))
        key_lines.update(spans)
        for line_no, line_spans in spans.items():
            for a, b in line_spans:
                add(line_no, a, b, PRIVATE_KEY)

    reported: dict[tuple[str, str | None], set[int]] = {}
    for line_no, secret_type, value in found:
        if 1 <= line_no <= len(lines):
            reported.setdefault((secret_type, value), set()).add(line_no)

    for (secret_type, value), on_lines in reported.items():
        if secret_type == PRIVATE_KEY and on_lines <= key_lines:
            continue
        for idx, line in enumerate(lines):
            line_no = idx + 1
            if value and (len(value) >= MIN_VALUE_LEN or secret_type == SECRET_KEYWORD):
                spans = _value_spans(line, value, short=len(value) < MIN_VALUE_LEN)
                if not spans and line_no in on_lines and len(value) >= MIN_VALUE_LEN:
                    spans = _pattern_spans(line, plugins.get(secret_type, []), value)
            else:
                spans = _pattern_spans(line, plugins.get(secret_type, []), value)
            if line_no in names:  # never replace part of a name in Python code
                spans = [(a, b) for a, b in spans
                         if not any(a < ne and ns < b for ns, ne in names[line_no])]  # fmt: skip
            if not spans and line_no in on_lines:
                spans = [(0, len(line))]  # can't locate the value: redact the line, don't leak it
            for a, b in spans:
                add(line_no, a, b, secret_type)
            if spans and line_no not in key_lines:
                redactions.add((line_no, value or secret_type))

    for line_no, spans in spans_by_line.items():
        lines[line_no - 1] = _apply_spans(lines[line_no - 1], spans)

    content = "\n".join(lines) + ("\n" if ends_with_newline and lines else "")
    return ScrubResult(content, len(redactions), sorted(findings))


def _apply_spans(line: str, spans: list[tuple[int, int, str]]) -> str:
    """Replace overlapping spans with one marker each (the type of the widest span wins)."""
    merged: list[list] = []
    for a, b, t in sorted(spans, key=lambda s: (s[0], -(s[1] - s[0]))):
        if merged and a < merged[-1][1]:
            if b - a > merged[-1][1] - merged[-1][0]:
                merged[-1][2] = t
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b, t])
    out, pos = [], 0
    for a, b, t in merged:
        out.append(line[pos:a])
        out.append(f"[REDACTED:{t}]")
        pos = b
    out.append(line[pos:])
    return "".join(out)
