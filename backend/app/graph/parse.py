"""Parse a repo's Python files into symbols, and resolve names across modules (B-5).

Pure functions over `{path: text}`; nothing here touches the database or runs repo code.

Symbols are module-level functions and classes, methods, and classes nested in classes. Defs
nested inside a function are not symbols: their calls count as calls of the enclosing function.
An `if __name__ == "__main__":` block at module level is the symbol `<module>.__main__`,
kind `function` (workplan F4).

Qualnames are dotted from the repo root (workplan §4.5): `backend/app/routers/qa.py` defines
`backend.app.routers.qa.create_question`. Repos often import with a different root (code under
`backend/` says `from app.services import x`), so absolute imports are matched against module
names by suffix, preferring the candidate that shares the importer's prefix.

Line numbers are `ast`'s: a def's `start_line` is the `def` line, not its first decorator.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from functools import cached_property

MAX_FOLLOW = 8  # re-export hops followed when resolving an imported name
MAX_QUALNAME = 512  # symbols.qualname is VARCHAR(512); MySQL refuses longer names
TOO_DEEP = "too deeply nested to analyse"


def join(prefix: str, name: str) -> str:
    """Dotted name; a root-level `__init__.py` has the empty module name, so no leading dot."""
    return f"{prefix}.{name}" if prefix else name


@dataclass
class Sym:
    qualname: str
    path: str
    module: str
    kind: str  # "function" | "method" | "class"
    start_line: int
    end_line: int
    node: ast.AST = field(repr=False, compare=False)
    class_qualname: str | None = None  # for methods: the owning class
    is_main_block: bool = False


@dataclass(frozen=True)
class Binding:
    """What an imported local name refers to, before resolution."""

    kind: str  # "module" (import a.b as x) or "from" (from base import name)
    base: str  # module path, already made absolute
    name: str = ""  # "from": the imported name; "module": the full dotted path of `import a.b`


@dataclass
class Module:
    name: str
    path: str
    tree: ast.Module = field(repr=False)
    is_package: bool = False
    bindings: dict[str, Binding] = field(default_factory=dict)
    # Module-level `x = Call(...)` assignments, for router/app detection.
    assigns: dict[str, ast.expr] = field(default_factory=dict, repr=False)


@dataclass
class ParsedRepo:
    modules: dict[str, Module]
    symbols: dict[str, Sym]
    parse_errors: list[dict]

    @cached_property
    def resolver(self) -> Resolver:
        return Resolver(self)


def module_name(path: str) -> tuple[str, bool]:
    """`a/b/c.py` -> ("a.b.c", False); `a/b/__init__.py` -> ("a.b", True)."""
    parts = path[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        return ".".join(parts[:-1]), True
    return ".".join(parts), False


def is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    t = node.test
    if not (isinstance(t, ast.Compare) and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq)):
        return False
    sides = [t.left, t.comparators[0]]
    has_name = any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)
    has_main = any(isinstance(s, ast.Constant) and s.value == "__main__" for s in sides)
    return has_name and has_main


def _block_statements(body: list[ast.stmt]):
    """Statements of a module or class body, looking into if/try/with/loops but not into defs."""
    for stmt in body:
        yield stmt
        if isinstance(stmt, ast.If) and is_main_guard(stmt):
            continue
        for attr in ("body", "orelse", "finalbody"):
            inner = getattr(stmt, attr, None)
            if isinstance(inner, list) and not isinstance(
                stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                yield from _block_statements(inner)
        for handler in getattr(stmt, "handlers", []) or []:
            yield from _block_statements(handler.body)
        for case in getattr(stmt, "cases", []) or []:  # match statements
            yield from _block_statements(case.body)


def _collect_symbols(module: Module, out: dict[str, Sym]) -> None:
    def visit(body: list[ast.stmt], prefix: str, owner: str | None) -> None:
        for stmt in _block_statements(body):
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                q = join(prefix, stmt.name)
                out[q] = Sym(q, module.path, module.name, "method" if owner else "function",
                             stmt.lineno, stmt.end_lineno or stmt.lineno, stmt, owner)  # fmt: skip
            elif isinstance(stmt, ast.ClassDef):
                q = join(prefix, stmt.name)
                out[q] = Sym(q, module.path, module.name, "class",
                             stmt.lineno, stmt.end_lineno or stmt.lineno, stmt, owner)  # fmt: skip
                visit(stmt.body, q, q)

    visit(module.tree.body, module.name, None)
    for stmt in module.tree.body:
        if is_main_guard(stmt):
            q = join(module.name, "__main__")
            out[q] = Sym(q, module.path, module.name, "function", stmt.lineno,
                         stmt.end_lineno or stmt.lineno, stmt, is_main_block=True)  # fmt: skip


def _absolute(module: Module, level: int, target: str | None) -> str:
    if level == 0:
        return target or ""
    parts = module.name.split(".") if module.name else []
    package = parts if module.is_package else parts[:-1]
    if level > 1:
        package = package[: len(package) - (level - 1)] if level - 1 <= len(package) else []
    return ".".join(package + ([target] if target else []))


def _collect_bindings(module: Module) -> None:
    """Imports anywhere in the module (function-local imports included); module level wins."""
    top_level = set(map(id, module.tree.body))
    for node in sorted(ast.walk(module.tree), key=lambda n: id(n) not in top_level):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    binding = Binding("module", a.name)
                    local = a.asname
                else:
                    local = a.name.split(".")[0]
                    # `import pkg.util` binds `pkg`; the full path is kept so `pkg` can act as
                    # a namespace when there is no pkg/__init__.py.
                    binding = Binding("module", local, a.name if "." in a.name else "")
                module.bindings.setdefault(local, binding)
        elif isinstance(node, ast.ImportFrom):
            base = _absolute(module, node.level, node.module)
            for a in node.names:
                if a.name != "*":
                    module.bindings.setdefault(a.asname or a.name, Binding("from", base, a.name))
    for stmt in _block_statements(module.tree.body):
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if isinstance(target, ast.Name):
                module.assigns[target.id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
            module.assigns[stmt.target.id] = stmt.value


def parse_repo(files: dict[str, str]) -> ParsedRepo:
    """Parse every `.py` file. Files that can't be analysed are reported (F5) and skipped: syntax
    errors, null bytes, and code nested so deeply that `ast` runs out of recursion or memory
    (repos are untrusted input, so one such file must not stop the rest)."""
    modules: dict[str, Module] = {}
    symbols: dict[str, Sym] = {}
    errors: list[dict] = []
    paths = [p for p in sorted(files) if p.endswith(".py")]
    packages = {module_name(p)[0] for p in paths if module_name(p)[1]}
    for path in paths:
        name, is_package = module_name(path)
        if not is_package and name in packages:  # like Python: a/b/__init__.py wins over a/b.py
            init = path[: -len(".py")] + "/__init__.py"
            errors.append({"path": path, "message": f"skipped: shadowed by the package {init}"})
            continue
        try:
            tree = ast.parse(files[path], filename=path)
            module = Module(name, path, tree, is_package)
            _collect_bindings(module)
            found: dict[str, Sym] = {}
            _collect_symbols(module, found)
        except SyntaxError as exc:
            errors.append({"path": path, "message": f"line {exc.lineno}: {exc.msg}"})
            continue
        except ValueError as exc:  # e.g. null bytes
            errors.append({"path": path, "message": str(exc)})
            continue
        except (RecursionError, MemoryError):
            errors.append({"path": path, "message": f"skipped: {TOO_DEEP}"})
            continue
        long_names = [q for q in found if len(q) > MAX_QUALNAME]
        for q in long_names:
            del found[q]
        if long_names:
            errors.append({"path": path, "message": f"{len(long_names)} definition(s) skipped: "
                           f"qualified name over {MAX_QUALNAME} characters"})  # fmt: skip
        modules[name] = module
        symbols.update(found)
    return ParsedRepo(modules, symbols, errors)


# --------------------------------------------------------------------------- resolution


@dataclass(frozen=True)
class Ref:
    """A resolved name: a repo module, a repo symbol, or a module-level variable."""

    kind: str  # "module" | "symbol" | "var" | "namespace" (a package without __init__.py)
    target: str  # module name, symbol qualname, or module name for a var
    name: str = ""  # var name when kind == "var"


class Resolver:
    def __init__(self, repo: ParsedRepo) -> None:
        self.repo = repo
        self._module_cache: dict[tuple[str, str], str | None] = {}

    # modules -----------------------------------------------------------------------------
    def find_module(self, name: str, importer: str) -> str | None:
        """Map an import path to a repo module, allowing a different source root."""
        key = (name, importer)
        if key in self._module_cache:
            return self._module_cache[key]
        found: str | None = None
        if name in self.repo.modules:
            found = name
        elif name:
            suffix = "." + name
            candidates = [m for m in self.repo.modules if m.endswith(suffix)]
            if candidates:
                sharing = [m for m in candidates if importer.startswith(m[: -len(suffix)] + ".")]
                pool = sharing or candidates
                if len(pool) == 1:
                    found = pool[0]
                elif sharing:  # deepest shared prefix wins
                    found = max(sharing, key=len)
        self._module_cache[key] = found
        return found

    # names -------------------------------------------------------------------------------
    def lookup(self, module: str, name: str, depth: int = 0) -> Ref | None:
        """What `name` means at the top level of repo module `module`."""
        if depth > MAX_FOLLOW or module not in self.repo.modules:
            return None
        q = join(module, name)
        if q in self.repo.symbols and not self.repo.symbols[q].is_main_block:
            return Ref("symbol", q)
        mod = self.repo.modules[module]
        binding = mod.bindings.get(name)
        if binding is not None:
            return self.resolve_binding(binding, module, depth + 1)
        if name in mod.assigns:
            return Ref("var", module, name)
        sub = self.find_module(q, module)
        if sub:
            return Ref("module", sub)
        return None

    def resolve_binding(self, binding: Binding, importer: str, depth: int = 0) -> Ref | None:
        if binding.kind == "module":
            target = self.find_module(binding.base, importer)
            if target:
                return Ref("module", target)
            # `import pkg.util` with no pkg/__init__.py: `pkg` is a namespace package. Only for
            # dotted imports, so `import json; json.loads()` never matches a repo module.
            return Ref("namespace", binding.base) if binding.name else None
        # Like Python: a name defined (or imported) in the package wins over a submodule. The
        # package itself may not exist as a file (a namespace package without __init__.py).
        base = self.find_module(binding.base, importer) if binding.base else None
        if base is not None:
            ref = self.lookup(base, binding.name, depth)
            if ref is not None:
                return ref
        full = f"{binding.base}.{binding.name}" if binding.base else binding.name
        sub = self.find_module(full, importer)
        return Ref("module", sub) if sub else None

    def attribute(self, ref: Ref, attr: str) -> Ref | None:
        if ref.kind == "namespace":
            full = f"{ref.target}.{attr}"
            sub = self.find_module(full, "")
            if sub:
                return Ref("module", sub)
            deeper = any(f".{m}.".find(f".{full}.") >= 0 for m in self.repo.modules)
            return Ref("namespace", full) if deeper else None
        if ref.kind == "module":
            return self.lookup(ref.target, attr)
        if ref.kind == "symbol" and self.repo.symbols[ref.target].kind == "class":
            found = self.class_member(ref.target, attr)
            return Ref("symbol", found) if found else None
        return None

    def class_member(self, class_q: str, attr: str, depth: int = 0) -> str | None:
        """A method or nested class on a repo class, searching repo base classes too."""
        if depth > MAX_FOLLOW:
            return None
        q = f"{class_q}.{attr}"
        if q in self.repo.symbols:
            return q
        cls = self.repo.symbols[class_q]
        for base in cls.node.bases:  # type: ignore[attr-defined]
            ref = self.expr(base, cls.module)
            if ref and ref.kind == "symbol" and self.repo.symbols[ref.target].kind == "class":
                found = self.class_member(ref.target, attr, depth + 1)
                if found:
                    return found
        return None

    def expr(self, node: ast.expr, module: str) -> Ref | None:
        """Resolve a Name or dotted Attribute chain at module scope."""
        if isinstance(node, ast.Name):
            return self.lookup(module, node.id)
        if isinstance(node, ast.Attribute):
            base = self.expr(node.value, module)
            return self.attribute(base, node.attr) if base else None
        return None
