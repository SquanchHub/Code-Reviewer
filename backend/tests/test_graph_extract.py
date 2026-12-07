"""B-5: entry-point kinds and call resolution on small in-memory repos."""

import textwrap

import pytest
from sqlalchemy import func, select

from app import models as m
from app.graph.build import GraphLockedError, build_graph, extract_graph
from app.graph.citations import split_lines


def repo(**files: str) -> dict[str, str]:
    """repo(**{"pkg/a.py": "..."}) with the code dedented."""
    return {path: textwrap.dedent(src).lstrip("\n") for path, src in files.items()}


def entries(files):
    return {e.qualname: (e.kind, e.line, e.label) for e in extract_graph(files).entries}


def resolved(files):
    return {(e.caller, e.callee, e.line) for e in extract_graph(files).edges if e.resolved}


def unresolved(files):
    return {(e.caller, e.callee_text, e.line) for e in extract_graph(files).edges if not e.resolved}


# ---------------------------------------------------------------------------- entry points

FLASK = repo(**{
    "web/__init__.py": "",
    "web/app.py": """
        from flask import Flask
        from .admin import bp

        app = Flask(__name__)
        app.register_blueprint(bp, url_prefix="/admin")

        @app.route("/plans", methods=["POST"])
        def create_plan():
            return "ok"

        @app.get("/health")
        def health():
            return "ok"
        """,
    "web/admin.py": """
        from flask import Blueprint

        bp = Blueprint("admin", __name__, url_prefix="/v1")

        @bp.route("/users")
        def list_users():
            return []
        """,
})  # fmt: skip


def test_flask_routes_and_blueprint_prefixes():
    assert entries(FLASK) == {
        "web.app.create_plan": ("route", 8, "POST /plans"),
        "web.app.health": ("route", 12, "GET /health"),
        "web.admin.list_users": ("route", 6, "GET /admin/v1/users"),
    }


IMPORTED_ROUTER = repo(**{
    "api/main.py": """
        from fastapi import FastAPI
        from api import routes

        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        """,
    "api/routing.py": """
        import fastapi
        router = fastapi.APIRouter(prefix="/plans")
        """,
    "api/routes.py": """
        from api.routing import router

        @router.post("")
        async def create(body: dict):
            return body

        @router.get(
            "/{plan_id}",
        )
        def show(plan_id: int):
            return plan_id

        def helper():
            @router.delete("/nested")  # nested defs are not symbols
            def inner():
                pass
        """,
})  # fmt: skip


def test_router_imported_from_another_module_with_prefixes():
    assert entries(IMPORTED_ROUTER) == {
        "api.routes.create": ("route", 4, "POST /api/plans"),
        "api.routes.show": ("route", 10, "GET /api/plans/{plan_id}"),  # def line, not decorator
    }


def test_decorator_on_unrelated_object_is_not_a_route():
    files = repo(**{"a.py": """
        import functools
        cache = {}

        @functools.cache
        def f():
            pass

        @cache.get
        def g():
            pass
        """})  # fmt: skip
    assert entries(files) == {}


CLI = repo(**{
    "tool/cli.py": """
        import argparse
        import click
        import typer
        from tool.jobs import export

        app = typer.Typer()

        @click.group()
        def cli():
            pass

        @cli.command(name="sync-all")
        def sync():
            pass

        @click.command()
        def hello_world():
            pass

        @app.command()
        def report():
            pass

        def build_parser():
            p = argparse.ArgumentParser()
            sub = p.add_subparsers()
            e = sub.add_parser("export")
            e.set_defaults(func=export)
            return p

        if __name__ == "__main__":
            args = build_parser().parse_args()
            args.func(args)
        """,
    "tool/jobs.py": """
        def export(args):
            return args
        """,
})  # fmt: skip


def test_cli_entry_points_and_main_block():
    assert entries(CLI) == {
        "tool.cli.sync": ("cli", 13, "cli sync-all"),
        "tool.cli.hello_world": ("cli", 17, "cli hello-world"),
        "tool.cli.report": ("cli", 21, "cli report"),
        "tool.jobs.export": ("cli", 1, "cli export"),
        "tool.cli.__main__": ("main", 31, "__main__ tool/cli.py"),
    }


def test_main_block_is_a_function_symbol_covering_the_block():
    sym = extract_graph(CLI).parsed.symbols["tool.cli.__main__"]
    assert (sym.kind, sym.start_line, sym.end_line) == ("function", 31, 33)  # F4
    assert ("tool.cli.__main__", "tool.cli.build_parser", 32) in resolved(CLI)


def test_test_files_are_not_entry_points():
    files = repo(**{
        "tests/test_api.py": """
            from fastapi import FastAPI
            app = FastAPI()

            @app.get("/x")
            def x():
                pass

            if __name__ == "__main__":
                x()
            """,
        "test_cli.py": "if __name__ == '__main__':\n    pass\n",
    })  # fmt: skip
    assert entries(files) == {}


# ---------------------------------------------------------------------------- call edges

SERVICES = repo(**{
    "backend/app/__init__.py": "",
    "backend/app/models/__init__.py": "from .plan import Plan\n",
    "backend/app/models/plan.py": """
        class Base:
            def save(self):
                return self.validate()

            def validate(self):
                return True

        class Plan(Base):
            @classmethod
            def make(cls):
                return cls.build()

            @classmethod
            def build(cls):
                return cls()

            @staticmethod
            def empty():
                return Plan()

            def finish(self):
                self.save()
                super().save()
        """,
    "backend/app/services/__init__.py": "",
    "backend/app/services/planner.py": """
        import json
        import app.services.util as u
        from app.models import Plan
        from ..services import util
        from . import util as util2

        def add(x):
            return x

        def plan_week(db, add_more):
            p = Plan()
            p.finish()
            Plan.empty(); Plan.empty()
            Plan.make()
            u.norm(1)
            util.norm(2)
            util2.norm(3)
            db.add(p)
            add(p)
            json.dumps({})

            def inner():
                return util.norm(4)

            items = [util.norm(i) for i in range(3)]
            return add_more(items, inner)

        def shadow(add):
            return add(1)

        def local_import():
            from .util import norm as n
            return n(5)
        """,
    "backend/app/services/util.py": """
        def norm(x):
            return x
        """,
})  # fmt: skip

P = "backend.app.services.planner"
MODELS = "backend.app.models.plan"


def test_resolution_rules():
    got = resolved(SERVICES)
    expected = {
        (f"{P}.plan_week", f"{MODELS}.Plan", 11),  # Class() through a package re-export
        (f"{P}.plan_week", f"{MODELS}.Plan.empty", 13),  # two calls on one line: one edge
        (f"{P}.plan_week", f"{MODELS}.Plan.make", 14),
        (f"{P}.plan_week", "backend.app.services.util.norm", 15),  # import a.b as u; u.f()
        (f"{P}.plan_week", "backend.app.services.util.norm", 16),  # from ..services import mod
        (f"{P}.plan_week", "backend.app.services.util.norm", 17),  # from . import mod as x
        (f"{P}.plan_week", f"{P}.add", 19),  # same-module def
        (f"{P}.plan_week", "backend.app.services.util.norm", 23),  # nested def: outer's call
        (f"{P}.plan_week", "backend.app.services.util.norm", 25),  # comprehension
        (f"{P}.local_import", "backend.app.services.util.norm", 33),  # function-local import
        (f"{MODELS}.Base.save", f"{MODELS}.Base.validate", 3),  # self.method()
        (f"{MODELS}.Plan.make", f"{MODELS}.Plan.build", 11),  # cls.method()
        (f"{MODELS}.Plan.empty", f"{MODELS}.Plan", 19),
        (f"{MODELS}.Plan.finish", f"{MODELS}.Base.save", 22),  # inherited via repo base class
    }
    assert sorted(expected - got) == []
    assert sorted(got - expected) == []  # nothing else resolves (see the unresolved test)


def test_unresolved_calls_keep_their_text():
    got = unresolved(SERVICES)
    assert (f"{P}.plan_week", "p.finish", 12) in got  # method on a local instance
    assert (f"{P}.plan_week", "db.add", 18) in got  # parameter, not the repo's add()
    assert (f"{P}.plan_week", "json.dumps", 20) in got  # library
    assert (f"{P}.plan_week", "add_more", 26) in got  # parameter
    assert (f"{P}.shadow", "add", 29) in got  # parameter shadows module-level add()
    assert (f"{MODELS}.Plan.finish", "super().save", 23) in got
    assert (f"{MODELS}.Plan.build", "cls", 15) in got


def test_features_bfs_depth_and_stop_rules():
    files = repo(**{"app.py": """
        from fastapi import FastAPI
        app = FastAPI()

        class Thing:
            def method(self):
                deep()

        @app.get("/a")
        def a():
            b()
            Thing()
            unknown()

        def b():
            c()
            a()

        def c():
            b()

        def deep():
            pass
        """})  # fmt: skip
    (feature,) = extract_graph(files).features
    assert feature.entry.qualname == "app.a"
    assert feature.depths == {"app.a": 0, "app.b": 1, "app.Thing": 1, "app.c": 2}


def test_parse_errors_are_reported_and_other_files_still_parse():
    files = repo(**{
        "good.py": "if __name__ == '__main__':\n    pass\n",
        "bad.py": "def f(:\n    pass\n",
        "README.md": "not python",
    })  # fmt: skip
    graph = extract_graph(files)
    assert graph.parse_errors == [{"path": "bad.py", "message": "line 1: invalid syntax"}]
    assert [e.qualname for e in graph.entries] == ["good.__main__"]


# ---------------------------------------------------------------------------- database


def test_build_graph_writes_rows_and_replaces_them_on_rerun(db):
    user = m.User(username="s1", password_hash="x", role=m.Role.student, display_name="S")
    course = m.Course(code="CS639", term="fa26", name="AI")
    db.add_all([user, course])
    db.flush()
    r = m.Repo(owner_id=user.id, course_id=course.id, name="cli")
    db.add(r)
    db.flush()
    for path, text in {**CLI, "notes.txt": "hello\n"}.items():
        db.add(m.RepoFile(repo_id=r.id, path=path, sha256="0" * 64,
                          line_count=len(split_lines(text)), content=text))  # fmt: skip
    db.commit()

    for _ in range(2):  # second run replaces, never duplicates
        build_graph(db, r.id)
        db.commit()

    syms = {s.qualname: s for s in db.scalars(select(m.Symbol).where(m.Symbol.repo_id == r.id))}
    assert len(syms) == len(extract_graph(CLI).parsed.symbols)
    main = syms["tool.cli.__main__"]
    assert (main.kind, main.entry_kind, main.is_entry_point) == (
        m.SymbolKind.function, m.EntryKind.main, True)  # fmt: skip
    assert syms["tool.jobs.export"].entry_kind is m.EntryKind.cli
    assert not syms["tool.cli.build_parser"].is_entry_point
    assert all(s.is_pure is False for s in syms.values())  # F12

    features = db.scalars(select(m.Feature).where(m.Feature.repo_id == r.id)).all()
    assert len(features) == 5 and all(f.name is None for f in features)  # names come from A-3
    main_feature = next(f for f in features if f.entry_symbol_id == main.id)
    members = select(m.FeatureSymbol).where(m.FeatureSymbol.feature_id == main_feature.id)
    depths = {db.get(m.Symbol, fs.symbol_id).qualname: fs.depth for fs in db.scalars(members)}
    assert depths == {"tool.cli.__main__": 0, "tool.cli.build_parser": 1}

    edges = db.scalars(select(m.CallEdge).where(m.CallEdge.repo_id == r.id)).all()
    assert len(edges) == len(extract_graph(CLI).edges)
    ghost = [e for e in edges if not e.resolved]
    assert ghost and all(e.callee_id is None and e.callee_text for e in ghost)


def test_build_graph_refuses_once_the_repo_has_review_sessions(db):
    # Rebuilding would cascade-delete questions, then answers and mastery (review of !8).
    user = m.User(username="s1", password_hash="x", role=m.Role.student, display_name="S")
    course = m.Course(code="CS639", term="fa26", name="AI")
    db.add_all([user, course])
    db.flush()
    r = m.Repo(owner_id=user.id, course_id=course.id, name="cli")
    db.add(r)
    db.flush()
    for path, text in CLI.items():
        db.add(m.RepoFile(repo_id=r.id, path=path, sha256="0" * 64,
                          line_count=len(split_lines(text)), content=text))  # fmt: skip
    db.commit()
    build_graph(db, r.id)
    db.add(m.ReviewSession(repo_id=r.id, user_id=user.id, time_budget_min=20))
    db.commit()
    before = {model: db.scalar(select(func.count()).select_from(model))
              for model in (m.Symbol, m.CallEdge, m.Feature, m.FeatureSymbol)}  # fmt: skip

    with pytest.raises(GraphLockedError) as e:
        build_graph(db, r.id)
    assert e.value.code == "graph_locked"
    db.rollback()
    after = {model: db.scalar(select(func.count()).select_from(model)) for model in before}
    assert after == before and before[m.Symbol] > 0


# ---------------------------------------------------------------------------- review of !10


def test_deeply_nested_file_is_a_parse_error_and_the_rest_still_extracts():
    deep = "x = " + "+".join(["a"] * 20000) + "\n"  # too deep for ast.parse
    ok = repo(**{"ok.py": "def f():\n    g()\n\ndef g():\n    pass\n"})
    g = extract_graph(ok | {"deep.py": deep})
    assert ("ok.f", "ok.g") in {(e.caller, e.callee) for e in g.edges}
    assert [e["path"] for e in g.parse_errors] == ["deep.py"]
    assert "too deeply nested" in g.parse_errors[0]["message"]


def test_callee_too_deep_to_unparse_becomes_a_placeholder(monkeypatch):
    import ast

    from app.graph import edges

    def deep_unparse(node):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(ast, "unparse", deep_unparse)
    g = extract_graph(repo(**{"a.py": "def f():\n    lib.call()\n"}))
    assert [(e.caller, e.callee_text) for e in g.edges] == [("a.f", edges.DEEP_TEXT)]
    assert g.parse_errors == []


def test_symbol_too_deep_to_analyse_keeps_no_edges_and_is_reported(monkeypatch):
    from app.graph import edges

    real = edges._symbol_edges

    def flaky(repo_, sym):
        if sym.qualname == "a.bad":
            raise RecursionError
        return real(repo_, sym)

    monkeypatch.setattr(edges, "_symbol_edges", flaky)
    src = "def bad():\n    good()\n\ndef good():\n    helper()\n\ndef helper():\n    pass\n"
    g = extract_graph(repo(**{"a.py": src}))
    assert {(e.caller, e.callee) for e in g.edges} == {("a.good", "a.helper")}
    assert g.parse_errors[0]["path"] == "a.py" and "a.bad" in g.parse_errors[0]["message"]


@pytest.mark.parametrize("with_init", [True, False], ids=["package", "namespace package"])
def test_import_of_a_submodule_resolves_with_or_without_init(with_init):
    files = {
        "pkg/util.py": "def helper():\n    pass\n",
        "main.py": "import pkg.util\n\ndef run():\n    pkg.util.helper()\n",
    }
    if with_init:
        files["pkg/__init__.py"] = ""
    assert ("main.run", "pkg.util.helper", 4) in resolved(repo(**files))


def test_plain_import_of_an_outside_module_never_matches_a_repo_module():
    files = repo(**{
        "app/json/loads.py": "def x():\n    pass\n",
        "main.py": "import json\n\ndef run():\n    json.loads('{}')\n",
    })  # fmt: skip
    assert resolved(files) == set()


def test_a_test_file_cannot_change_a_route_prefix():
    files = repo(**{
        "aaa_tests/test_routes.py": """
            from fastapi import FastAPI
            from app.api import router
            t = FastAPI()
            t.include_router(router, prefix="/zzz")
        """,
        "app/api.py": """
            from fastapi import APIRouter
            router = APIRouter()

            @router.get("/x")
            def x():
                pass
        """,
        "app/main.py": """
            from fastapi import FastAPI
            from app.api import router
            app = FastAPI()
            app.include_router(router, prefix="/api")
        """,
    })  # fmt: skip
    assert entries(files)["app.api.x"][2] == "GET /api/x"


def test_root_init_gives_names_without_a_leading_dot():
    g = extract_graph(repo(**{"__init__.py": "def f():\n    pass\n"}))
    assert set(g.parsed.symbols) == {"f"}


def test_package_wins_over_a_module_with_the_same_name():
    g = extract_graph(repo(**{
        "a/b.py": "def from_module():\n    pass\n",
        "a/b/__init__.py": "def from_package():\n    pass\n",
    }))  # fmt: skip
    assert set(g.parsed.symbols) == {"a.b.from_package"}
    assert g.parse_errors == [
        {"path": "a/b.py", "message": "skipped: shadowed by the package a/b/__init__.py"}
    ]


def test_functions_defined_inside_a_match_block_are_symbols():
    src = """
        match MODE:
            case "fast":
                def run():
                    pass
            case _:
                def run_slow():
                    pass
    """
    g = extract_graph(repo(**{"m.py": src}))
    assert {"m.run", "m.run_slow"} <= set(g.parsed.symbols)


def test_qualname_over_512_characters_is_skipped_and_reported():
    long_dir = "/".join(["d" * 60] * 9)  # module name alone is over 512 characters
    g = extract_graph(repo(**{
        f"{long_dir}/mod.py": "def f():\n    pass\n",
        "short.py": "def g():\n    pass\n",
    }))  # fmt: skip
    assert set(g.parsed.symbols) == {"short.g"}
    assert "over 512 characters" in g.parse_errors[0]["message"]
