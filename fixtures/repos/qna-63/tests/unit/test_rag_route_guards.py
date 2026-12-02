"""
Guard test for the RAG router (docs/design-rag.md §13, §16): every route on
`rag.router` except `view` depends directly on `require_rag_member` or
`require_rag_staff`, so a new route can't skip the course-existence check.

Run with:
    cd tests/unit && pytest test_rag_route_guards.py -v
"""

from __future__ import annotations

from fastapi.routing import APIRoute

from app.routers import rag
from app.routers.rag import require_rag_member, require_rag_staff

# The only route allowed without a wrapper: it is authorized by its ticket,
# not a Bearer token (§9.4), and re-checks the course itself.
_UNGUARDED = {"/courses/{course_id}/rag/view"}


def _routes() -> list[APIRoute]:
    return [r for r in rag.router.routes if isinstance(r, APIRoute)]


def test_router_has_routes():
    assert _routes()


def test_every_route_depends_on_a_rag_wrapper():
    missing = []
    for route in _routes():
        if route.path in _UNGUARDED:
            continue
        calls = {d.call for d in route.dependant.dependencies}
        if not calls & {require_rag_member, require_rag_staff}:
            missing.append(f"{sorted(route.methods)} {route.path}")
    assert not missing, (
        f"routes without require_rag_member/require_rag_staff: {missing}"
    )


def test_every_route_has_the_course_id_path_parameter():
    for route in _routes():
        assert route.path.startswith("/courses/{course_id}/rag/"), route.path


def test_staff_wrapper_includes_the_course_check():
    from fastapi.dependencies.utils import get_dependant

    dependant = get_dependant(path="/courses/{course_id}/rag/x", call=require_rag_staff)
    assert require_rag_member in {d.call for d in dependant.dependencies}
