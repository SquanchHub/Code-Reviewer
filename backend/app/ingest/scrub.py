"""Secret scrub (B-4): runs before any content is stored or sent to the model (spec AI pipeline).

* File-name rules (spec): `.env*`, `*.pem`, `id_rsa*`, `*.key`. The whole file is replaced by
  one line, `[REDACTED:<rule>]`, and counts as one redaction.
* Every other text file is scanned with `detect-secrets` (its normal plugins and filters, the
  same as `detect-secrets scan`). Each finding's value is replaced in place by
  `[REDACTED:<type>]`, e.g. `[REDACTED:AWS Access Key]`.

Line numbers never change: values are replaced inside their line, and a private-key block
(`-----BEGIN ... PRIVATE KEY-----` up to its `-----END`) has each of its lines replaced. So
graph line ranges and question citations into scrubbed files stay correct. Line endings are
normalized to `\\n` (split the same way as `app.graph.citations.split_lines`).

For pattern detectors whose reported value is only part of the secret (detect-secrets reports
just `ghp` for a GitHub token), the whole pattern match containing the value is redacted.

The report (`ScrubResult.findings`) holds line numbers and types only, never a secret value.
"""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass, field
from fnmatch import fnmatch

from detect_secrets import SecretsCollection
from detect_secrets.core.plugins.util import get_mapping_from_secret_type_to_class
from detect_secrets.plugins.base import RegexBasedDetector
from detect_secrets.settings import default_settings

from app.graph.citations import split_lines

FILENAME_RULES = [  # (pattern on the file's base name, label)
    (".env*", "env file"),
    ("*.pem", "pem file"),
    ("id_rsa*", "ssh key file"),
    ("*.key", "key file"),
]
PRIVATE_KEY = "Private Key"
MAX_KEY_BLOCK_LINES = 200
MIN_VALUE_LEN = 8


@dataclass
class ScrubResult:
    content: str
    redaction_count: int
    findings: list[tuple[int, str]] = field(default_factory=list)  # (line, type); no values


def filename_rule(path: str) -> str | None:
    base = path.rsplit("/", 1)[-1]
    return next((label for pattern, label in FILENAME_RULES if fnmatch(base, pattern)), None)


def scrub_files(files: dict[str, str]) -> dict[str, ScrubResult]:
    """Scrub many text files with one detect-secrets setup. `{path: text}` in, results out."""
    results: dict[str, ScrubResult] = {}
    with default_settings(), tempfile.TemporaryDirectory(prefix="viva-scrub-") as tmp:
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
            results[path] = _redact(text, found, plugins)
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


def _spans(line: str, secret_type: str, value: str | None, plugins) -> list[tuple[int, int]]:
    """Where to redact. The value itself when it is long enough to be the secret; otherwise
    (e.g. `ghp` for a GitHub token) the detector's whole pattern match around it."""
    spans = []
    if value and len(value) >= MIN_VALUE_LEN:
        start = line.find(value)
        while start != -1:
            spans.append((start, start + len(value)))
            start = line.find(value, start + 1)
    if not spans:
        for regex in plugins.get(secret_type, []):
            for m in regex.finditer(line):
                if value is None or value in m.group(0):
                    spans.append(m.span(0))
    return spans


def _redact(text: str, found: list[tuple[int, str, str | None]], plugins) -> ScrubResult:
    lines = split_lines(text)
    ends_with_newline = text.endswith(("\n", "\r"))
    redactions: set[tuple[int, str]] = set()
    findings: set[tuple[int, str]] = set()
    whole_lines: dict[int, str] = {}
    spans_by_line: dict[int, list[tuple[int, int, str]]] = {}

    for line_no, secret_type, value in found:
        if not 1 <= line_no <= len(lines):
            continue
        findings.add((line_no, secret_type))
        if secret_type == PRIVATE_KEY:
            end = line_no
            last = min(len(lines), line_no + MAX_KEY_BLOCK_LINES)
            while end < last and "-----END" not in lines[end - 1]:
                end += 1
            for n in range(line_no, end + 1):
                whole_lines[n] = secret_type
            redactions.add((line_no, PRIVATE_KEY))
            continue
        spans = _spans(lines[line_no - 1], secret_type, value, plugins)
        if not spans:  # can't locate the value: redact the whole line rather than leak it
            whole_lines[line_no] = secret_type
        spans_by_line.setdefault(line_no, []).extend((a, b, secret_type) for a, b in spans)
        redactions.add((line_no, value or secret_type))

    for line_no, spans in spans_by_line.items():
        if line_no in whole_lines:
            continue
        lines[line_no - 1] = _apply_spans(lines[line_no - 1], spans)
    for line_no, secret_type in whole_lines.items():
        lines[line_no - 1] = f"[REDACTED:{secret_type}]"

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
