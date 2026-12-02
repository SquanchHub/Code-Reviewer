"""B-5 acceptance: the extractor matches every hand-written answer key (workplan §4.5).

Parametrized over fixtures/answer_keys/*.json; each key's repo is fixtures/repos/<repo>/.
For each key:
* entry points: exactly the key's (qualname, path, def line, kind), and the key's labels;
* edges: every key edge is found as a resolved edge (recall);
* no wrong edges: a resolved edge from a caller the key covers must be in the key, unless the
  call sits at a location the key lists as "ambiguous" (don't-care: neither a miss nor a
  false positive), or is listed in an optional "not_edges" list as a must-not-resolve.
"""

import json
import re
from functools import cache
from pathlib import Path

import pytest

from app.graph.build import Graph, extract_graph

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"
KEYS = sorted((FIXTURES / "answer_keys").glob("*.json"))


@cache
def load(key_path: Path) -> tuple[dict, Graph]:
    key = json.loads(key_path.read_text(encoding="utf-8"))
    root = FIXTURES / "repos" / key["repo"]
    files = {}
    for p in root.rglob("*"):
        if p.is_file():
            try:
                files[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
    return key, extract_graph(files)


def ambiguous_locations(key: dict) -> set[tuple[str, int]]:
    """`"where": "a/b.py:12"`, `"a/b.py:63-65"` or `"a/b.py:55, 130, 140"` -> (path, line)s."""
    out = set()
    for item in key.get("ambiguous", []):
        m = re.match(r"\s*([^:]+):(.*)", item["where"])
        if not m:
            continue
        for lo, hi in re.findall(r"(\d+)(?:-(\d+))?", m.group(2)):
            out.update((m.group(1).strip(), n) for n in range(int(lo), int(hi or lo) + 1))
    return out


ids = [p.stem for p in KEYS]


@pytest.mark.parametrize("key_path", KEYS, ids=ids)
def test_entry_points_match_key(key_path):
    key, graph = load(key_path)
    expected = {(e["qualname"], e["path"], e["line"], e["kind"]) for e in key["entry_points"]}
    found = {(e.qualname, e.path, e.line, e.kind) for e in graph.entries}
    assert sorted(expected - found) == [], "entry points missed"
    assert sorted(found - expected) == [], "entry points not in the key"


@pytest.mark.parametrize("key_path", KEYS, ids=ids)
def test_entry_point_labels_match_key(key_path):
    key, graph = load(key_path)
    labels = {e.qualname: e.label for e in graph.entries}
    wrong = [
        (e["qualname"], e["label"], labels.get(e["qualname"]))
        for e in key["entry_points"]
        if "label" in e and labels.get(e["qualname"]) != e["label"]
    ]
    assert wrong == []


@pytest.mark.parametrize("key_path", KEYS, ids=ids)
def test_every_key_edge_is_found(key_path):
    key, graph = load(key_path)
    expected = {(e["caller"], e["callee"], e["line"]) for e in key["edges"]}
    found = {(e.caller, e.callee, e.line) for e in graph.edges if e.resolved}
    missed = sorted(expected - found)
    assert missed == [], f"{len(missed)} of {len(expected)} key edges missed"


@pytest.mark.parametrize("key_path", KEYS, ids=ids)
def test_no_wrong_edges_from_key_callers(key_path):
    key, graph = load(key_path)
    expected = {(e["caller"], e["callee"], e["line"]) for e in key["edges"]}
    callers = {c for c, _, _ in expected} | {e["qualname"] for e in key["entry_points"]}
    dont_care = ambiguous_locations(key)
    must_not = {(e["caller"], e["callee"], e["line"]) for e in key.get("not_edges", [])}
    symbols = graph.parsed.symbols
    wrong = sorted(
        (e.caller, e.callee, e.line)
        for e in graph.edges
        if e.resolved
        and e.caller in callers
        and (e.caller, e.callee, e.line) not in expected
        and (symbols[e.caller].path, e.line) not in dont_care
    )
    assert wrong == [], f"{len(wrong)} resolved edges the key does not have"
    found = {(e.caller, e.callee, e.line) for e in graph.edges if e.resolved}
    assert sorted(found & must_not) == []


@pytest.mark.parametrize("key_path", KEYS, ids=ids)
def test_repo_parses_cleanly(key_path):
    _, graph = load(key_path)
    assert graph.parse_errors == []
