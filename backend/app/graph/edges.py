"""Call edges from `ast` only (B-5). No repo code is imported or run.

For each function, method and `__main__` block, every call in its body becomes an edge:

* resolved, when the callee is a repo symbol reached through: a def in the same module, an
  `import` / `from ... import ... as ...` (re-exports followed), `module.func()`, `self.method()`
  or `cls.method()` (repo base classes searched), `Class.method()`, or `Class()` (an edge to the
  class itself; class bodies are not followed);
* otherwise unresolved: `callee_id` NULL, `resolved = false`, `callee_text = ast.unparse(func)`.

A local variable or parameter that shadows a module-level name is never resolved (so
`db.add(...)` on a parameter `db` can't link to a repo function named `add`).
One edge per (caller, callee, line): two calls to the same callee on a line are one edge.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from app.graph.parse import TOO_DEEP, ParsedRepo, Ref, Sym

MAX_CALLEE_TEXT = 500
DEEP_TEXT = "<expression too deep>"


def callee_text(func: ast.expr) -> str:
    """`ast.unparse` of the callee, cut to MAX_CALLEE_TEXT. `unparse` recurses, so an expression
    that parsed but is too deep for it gets a placeholder instead of crashing the extraction."""
    try:
        return ast.unparse(func)[:MAX_CALLEE_TEXT]
    except RecursionError:
        return DEEP_TEXT


@dataclass(frozen=True)
class Edge:
    caller: str
    callee: str | None  # qualname when resolved
    callee_text: str
    line: int

    @property
    def resolved(self) -> bool:
        return self.callee is not None


def _body_nodes(sym: Sym):
    """Every node inside the symbol's body (nested defs and lambdas included)."""
    node = sym.node
    for stmt in node.body:  # type: ignore[attr-defined]
        yield from ast.walk(stmt)


def _local_names(sym: Sym) -> set[str]:
    names: set[str] = set()
    node = sym.node
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        a = node.args
        for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]:
            if arg is not None:
                names.add(arg.arg)
    for n in _body_nodes(sym):
        if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            names.add(n.id)
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(n.name)
        elif isinstance(n, ast.arg):
            names.add(n.arg)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            continue  # local imports resolve through the module's bindings
    if sym.is_main_block:
        names.clear()  # a __main__ block runs at module scope: its names are module names
    return names


def _attr_chain(node: ast.expr) -> tuple[ast.expr, list[str]]:
    attrs: list[str] = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    return node, attrs[::-1]


def resolve_call(repo: ParsedRepo, sym: Sym, func: ast.expr, local: set[str]) -> str | None:
    r = repo.resolver
    base, attrs = _attr_chain(func)
    if not isinstance(base, ast.Name):
        return None
    ref: Ref | None
    if base.id in ("self", "cls") and sym.class_qualname and attrs:
        member = r.class_member(sym.class_qualname, attrs[0])
        ref = Ref("symbol", member) if member else None
        attrs = attrs[1:]
    elif base.id in local:
        return None
    else:
        ref = r.lookup(sym.module, base.id)
    for attr in attrs:
        if ref is None:
            return None
        ref = r.attribute(ref, attr)
    if ref is None or ref.kind != "symbol":
        return None
    if repo.symbols[ref.target].is_main_block:
        return None
    return ref.target


def _symbol_edges(repo: ParsedRepo, sym: Sym) -> list[Edge]:
    edges: list[Edge] = []
    local = _local_names(sym)
    seen: set[tuple[str, int]] = set()
    calls = [n for n in _body_nodes(sym) if isinstance(n, ast.Call)]
    for call in sorted(calls, key=lambda c: (c.lineno, c.col_offset)):
        callee = resolve_call(repo, sym, call.func, local)
        text = callee_text(call.func)
        key = (callee or "\0" + text, call.lineno)
        if key in seen:
            continue
        seen.add(key)
        edges.append(Edge(sym.qualname, callee, text, call.lineno))
    return edges


def extract_edges(repo: ParsedRepo) -> list[Edge]:
    """Every symbol's calls. A symbol too deep to analyse keeps no edges and is reported in
    `repo.parse_errors`; the other symbols are unaffected."""
    edges: list[Edge] = []
    for sym in repo.symbols.values():
        if sym.kind == "class":
            continue
        try:
            edges += _symbol_edges(repo, sym)
        except (RecursionError, MemoryError):
            msg = f"calls in {sym.qualname[-200:]} skipped: {TOO_DEEP}"
            repo.parse_errors.append({"path": sym.path, "message": msg})
    return edges
