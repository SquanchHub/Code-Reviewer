"""Entry points (B-5): where a feature starts.

* `route`: a function decorated with `.get/.post/.put/.patch/.delete/.head/.options/.route/
  .api_route` on a name bound to `FastAPI()`, `APIRouter()`, `Flask()` or `Blueprint()`,
  including a router imported from another module (`from .routes import router`).
* `main`: an `if __name__ == "__main__":` block (workplan F4).
* `cli`: `@click.command`, `@<group>.command` (click groups, typer apps), and argparse
  `<parser>.set_defaults(func=<function>)`.

Files under a `tests/` or `test/` directory, and `test_*.py` / `*_test.py` files, are not
searched: a test that builds a throwaway app is not a feature of the student's program.

Labels are for display (`POST /api/plan`, `__main__ scripts/seed.py`, `cli export`). Route
labels include `APIRouter(prefix=...)` and `include_router(..., prefix=...)` /
`register_blueprint(..., url_prefix=...)` prefixes found anywhere in the repo.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

from app.graph.parse import ParsedRepo, Ref, Sym

ROUTE_VERBS = {"get", "post", "put", "patch", "delete", "head", "options", "route", "api_route"}
APP_CONSTRUCTORS = {"FastAPI", "APIRouter", "Flask", "Blueprint"}


@dataclass(frozen=True)
class EntryPoint:
    qualname: str
    kind: str  # "route" | "main" | "cli"
    path: str
    line: int
    label: str


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    return (
        any(p in ("tests", "test") for p in parts[:-1])
        or name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
    )


def _call_name(node: ast.expr) -> str | None:
    f = node.func if isinstance(node, ast.Call) else None
    if isinstance(f, ast.Name):
        return f.id
    if isinstance(f, ast.Attribute):
        return f.attr
    return None


def _str_arg(call: ast.Call, index: int, *keywords: str) -> str | None:
    for kw in call.keywords:
        if kw.arg in keywords and isinstance(kw.value, ast.Constant):
            return kw.value.value if isinstance(kw.value.value, str) else None
    if len(call.args) > index and isinstance(call.args[index], ast.Constant):
        v = call.args[index].value
        return v if isinstance(v, str) else None
    return None


class _Apps:
    """Module-level variables bound to an app/router constructor, with their URL prefixes."""

    def __init__(self, repo: ParsedRepo) -> None:
        self.repo = repo
        self.own_prefix: dict[tuple[str, str], str] = {}
        self.parents: dict[tuple[str, str], list[tuple[tuple[str, str], str]]] = {}
        # Test files are skipped here too: a test that mounts the router at another prefix
        # must not change the real route's label.
        modules = [mod for mod in repo.modules.values() if not is_test_path(mod.path)]
        for mod in modules:
            for name, value in mod.assigns.items():
                if isinstance(value, ast.Call) and _call_name(value) in APP_CONSTRUCTORS:
                    prefix = _str_arg(value, 99, "prefix", "url_prefix") or ""
                    self.own_prefix[(mod.name, name)] = prefix
        for mod in modules:
            for node in ast.walk(mod.tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                    continue
                if node.func.attr not in ("include_router", "register_blueprint") or not node.args:
                    continue
                child = self.var_of(node.args[0], mod.name)
                parent = self.var_of(node.func.value, mod.name)
                if child:
                    prefix = _str_arg(node, 99, "prefix", "url_prefix") or ""
                    self.parents.setdefault(child, []).append((parent or ("", ""), prefix))

    def var_of(self, node: ast.expr, module: str) -> tuple[str, str] | None:
        """(module, name) of the app/router variable an expression refers to."""
        r = self.repo.resolver
        ref: Ref | None
        if isinstance(node, ast.Name):
            ref = r.lookup(module, node.id)
        elif isinstance(node, ast.Attribute):
            base = r.expr(node.value, module)
            ref = r.attribute(base, node.attr) if base else None
        else:
            return None
        if ref and ref.kind == "var" and (ref.target, ref.name) in self.own_prefix:
            return (ref.target, ref.name)
        return None

    def full_prefix(self, var: tuple[str, str], depth: int = 0) -> str:
        own = self.own_prefix.get(var, "")
        mounts = self.parents.get(var)
        if not mounts or depth > 5:
            return own
        # Prefer a mount on an app or router we could resolve over one on an unknown object.
        parent, prefix = next((mt for mt in mounts if mt[0] != ("", "")), mounts[0])
        above = self.full_prefix(parent, depth + 1) if parent != ("", "") else ""
        return above + prefix + own


def _route_label(dec: ast.Call, verb: str, prefix: str) -> str:
    path = _str_arg(dec, 0, "path", "rule") or ""
    if verb in ("route", "api_route"):
        methods = next((kw.value for kw in dec.keywords if kw.arg == "methods"), None)
        method = "GET"
        if isinstance(methods, (ast.List, ast.Tuple)) and methods.elts:
            first = methods.elts[0]
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                method = first.value.upper()
    else:
        method = verb.upper()
    return f"{method} {prefix}{path}".rstrip() if (prefix or path) else method


def find_entry_points(repo: ParsedRepo) -> list[EntryPoint]:
    apps = _Apps(repo)
    found: dict[str, EntryPoint] = {}

    def add(sym: Sym, kind: str, label: str) -> None:
        if sym.qualname not in found and not is_test_path(sym.path):
            found[sym.qualname] = EntryPoint(sym.qualname, kind, sym.path, sym.start_line, label)

    for sym in repo.symbols.values():
        if sym.is_main_block:
            add(sym, "main", f"__main__ {sym.path}")
            continue
        if sym.kind == "class":
            continue
        for dec in sym.node.decorator_list:  # type: ignore[attr-defined]
            call = dec if isinstance(dec, ast.Call) else None
            func = call.func if call else dec
            if not isinstance(func, ast.Attribute):
                continue
            if func.attr in ROUTE_VERBS:
                var = apps.var_of(func.value, sym.module)
                if var is not None:
                    label = _route_label(call, func.attr, apps.full_prefix(var)) if call else ""
                    add(sym, "route", label or func.attr.upper())
                    break
            if func.attr == "command":
                name = (_str_arg(call, 0, "name") if call else None) or sym.node.name
                add(sym, "cli", f"cli {name.replace('_', '-')}")
                break

    # argparse: <parser>.set_defaults(func=<function>)
    for mod in repo.modules.values():
        if is_test_path(mod.path):
            continue
        for node in ast.walk(mod.tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr != "set_defaults":
                continue
            for kw in node.keywords:
                if kw.arg != "func":
                    continue
                ref = repo.resolver.expr(kw.value, mod.name)
                if ref and ref.kind == "symbol":
                    sym = repo.symbols[ref.target]
                    if sym.kind in ("function", "method"):
                        add(sym, "cli", f"cli {sym.qualname.rsplit('.', 1)[-1]}")
    return sorted(found.values(), key=lambda e: (e.path, e.line))
