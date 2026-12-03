"""B-2: get_lines / verify_citation edge cases (workplan §4.2)."""

import hashlib

import pytest
from sqlalchemy import event

from app import models as m
from app.graph import citations
from app.graph.citations import CitationError, get_lines, split_lines, verify_citation

ROUTES = '''\
"""Routes for plan_week. Mentions create_plan only in this docstring."""
from services.planner import plan_week


def create_plan(user):
    # TODO: replan when the week changes; never call delete_plan here
    week = plan_week(user)
    label = "delete_plan is not called"
    return {"week": week, "label": f"{label} for {user.name}"}


class Planner:
    def build(self):
        return self.replan()

    def replan(self):
        note = """
        build summarize
        """
        return note


if __name__ == "__main__":
    create_plan(None)
'''
# Line numbers used below:
#  1 module docstring (mentions plan_week, create_plan)   5 def create_plan
#  6 comment (replan, delete_plan)                         7 plan_week call
#  8 string (delete_plan)                                  9 f-string: {label}, {user.name}
# 12 class Planner   13 def build   14 self.replan()   16 def replan
# 17-19 triple-quoted string spanning lines (build, summarize)   23 __main__ guard   24 call


@pytest.fixture(autouse=True)
def _fresh_cache():
    citations.clear_cache()  # file ids restart at 1 in every test database
    yield
    citations.clear_cache()


def add_file(db, repo_id: int, path: str, content: str) -> m.RepoFile:
    digest = hashlib.sha256(content.encode()).hexdigest()
    row = m.RepoFile(repo_id=repo_id, path=path, line_count=len(split_lines(content)),
                     sha256=digest, content=content)  # fmt: skip
    db.add(row)
    db.flush()
    return row


@pytest.fixture
def repo(db):
    user = m.User(username="s1", password_hash="x", role=m.Role.student, display_name="S")
    course = m.Course(code="CS639", term="fa26", name="AI")
    db.add_all([user, course])
    db.flush()
    repo = m.Repo(owner_id=user.id, course_id=course.id, name="p3")
    other = m.Repo(owner_id=user.id, course_id=course.id, name="other")
    db.add_all([repo, other])
    db.flush()

    def add(r, path, content):
        add_file(db, r.id, path, content)

    add(repo, "api/routes.py", ROUTES)
    add(repo, "web/app.js", "// call renderPlan later\nconst s = 'renderPlan';\nrenderPlans();\n")
    add(repo, "broken.py", "def f(:\n    helper()\n    # helper2\n")
    add(repo, "crlf.py", "a = 1\r\nb = a\r\n")
    add(other, "secret.py", "def hidden():\n    pass\n")
    db.commit()
    return repo


# ---------------------------------------------------------------------------- get_lines


def test_get_lines_happy_path(db, repo):
    assert get_lines(db, repo.id, "api/routes.py", 5, 7) == [
        "def create_plan(user):",
        "    # TODO: replan when the week changes; never call delete_plan here",
        "    week = plan_week(user)",
    ]


def test_get_lines_single_line_first_and_last(db, repo):
    total = len(split_lines(ROUTES))
    assert get_lines(db, repo.id, "api/routes.py", 1, 1)[0].startswith('"""Routes')
    assert get_lines(db, repo.id, "api/routes.py", total, total) == ["    create_plan(None)"]
    assert len(get_lines(db, repo.id, "api/routes.py", 1, total)) == total


def test_trailing_newline_is_not_an_extra_line(db, repo):
    assert split_lines("a\nb\n") == ["a", "b"]
    assert split_lines("a\r\nb\rc") == ["a", "b", "c"]
    assert get_lines(db, repo.id, "crlf.py", 1, 2) == ["a = 1", "b = a"]
    with pytest.raises(CitationError):
        get_lines(db, repo.id, "crlf.py", 3, 3)


@pytest.mark.parametrize(
    ("start", "end"),
    [(0, 3), (-1, 2), (1, 25), (25, 25), (100, 200)],
    ids=["start-zero", "negative", "end-past-eof", "one-past-eof", "far-out"],
)
def test_get_lines_out_of_range(db, repo, start, end):
    with pytest.raises(CitationError) as err:
        get_lines(db, repo.id, "api/routes.py", start, end)
    assert err.value.code == "out_of_range"


def test_get_lines_start_after_end(db, repo):
    with pytest.raises(CitationError) as err:
        get_lines(db, repo.id, "api/routes.py", 7, 5)
    assert err.value.code == "bad_range"


@pytest.mark.parametrize("bad", ["7", 7.0, None, True])
def test_get_lines_non_integer_lines(db, repo, bad):
    with pytest.raises(CitationError):
        get_lines(db, repo.id, "api/routes.py", bad, 8)


@pytest.mark.parametrize("path", ["nope.py", "", "API/routes.py", "/api/routes.py",
                                  "../api/routes.py", "api/../../etc/passwd"])  # fmt: skip
def test_get_lines_missing_file(db, repo, path):
    with pytest.raises(CitationError) as err:
        get_lines(db, repo.id, path, 1, 1)
    assert err.value.code == "file_not_found"


def test_get_lines_normalises_dot_slash(db, repo):
    assert get_lines(db, repo.id, "./api/routes.py", 5, 5) == ["def create_plan(user):"]


def test_get_lines_cannot_read_another_repos_file(db, repo):
    with pytest.raises(CitationError):
        get_lines(db, repo.id, "secret.py", 1, 1)
    with pytest.raises(CitationError):
        get_lines(db, 9999, "api/routes.py", 1, 1)


# ---------------------------------------------------------------------------- verify_citation


def test_verify_happy_path_uses_last_name_part(db, repo):
    assert verify_citation(db, repo.id, "api/routes.py", 5, 9, "api.routes.create_plan")
    assert verify_citation(db, repo.id, "api/routes.py", 7, 7, "services.planner.plan_week")
    assert verify_citation(db, repo.id, "api/routes.py", 13, 14, "api.routes.Planner.build")
    assert verify_citation(db, repo.id, "api/routes.py", 14, 14, "Planner.replan")  # self.replan()
    assert verify_citation(db, repo.id, "api/routes.py", 5, 5, "create_plan()")
    assert verify_citation(db, repo.id, "api/routes.py", 7, 7, "plan_week")


def test_verify_symbol_outside_cited_lines(db, repo):
    assert not verify_citation(db, repo.id, "api/routes.py", 12, 14, "create_plan")


def test_verify_symbol_only_in_comment(db, repo):
    assert not verify_citation(db, repo.id, "api/routes.py", 6, 6, "delete_plan")
    assert not verify_citation(db, repo.id, "api/routes.py", 5, 7, "replan")


def test_verify_symbol_only_in_string(db, repo):
    assert not verify_citation(db, repo.id, "api/routes.py", 8, 8, "delete_plan")
    # Module docstring mentions create_plan and plan_week.
    assert not verify_citation(db, repo.id, "api/routes.py", 1, 1, "create_plan")


def test_verify_symbol_inside_multiline_string_started_above_range(db, repo):
    # Lines 18-19 are inside a triple-quoted string that opens on line 17.
    assert not verify_citation(db, repo.id, "api/routes.py", 18, 19, "summarize")
    assert not verify_citation(db, repo.id, "api/routes.py", 18, 18, "build")


def test_verify_fstring_literal_text_vs_expression(db, repo):
    # f"{label} for {user.name}": `label` and `name` are code, the word "for" is literal text.
    assert verify_citation(db, repo.id, "api/routes.py", 9, 9, "label")
    assert verify_citation(db, repo.id, "api/routes.py", 9, 9, "User.name")


def test_verify_substring_of_longer_identifier_does_not_match(db, repo):
    # `plan` only appears inside plan_week / create_plan / replan.
    assert not verify_citation(db, repo.id, "api/routes.py", 5, 9, "plan")
    assert not verify_citation(db, repo.id, "api/routes.py", 7, 7, "plan_wee")
    assert not verify_citation(db, repo.id, "api/routes.py", 7, 7, "week_plan")


def test_verify_main_block_f4(db, repo):
    assert verify_citation(db, repo.id, "api/routes.py", 23, 24, "api.routes.__main__")
    assert not verify_citation(db, repo.id, "api/routes.py", 5, 9, "api.routes.__main__")


@pytest.mark.parametrize(
    ("path", "start", "end"),
    [("api/routes.py", 7, 5), ("api/routes.py", 0, 7), ("api/routes.py", 7, 99),
     ("missing.py", 1, 1), ("secret.py", 1, 1)],
    ids=["start-after-end", "start-zero", "end-past-eof", "missing-file", "other-repo"],
)  # fmt: skip
def test_verify_bad_citation_returns_false_not_raises(db, repo, path, start, end):
    assert verify_citation(db, repo.id, path, start, end, "plan_week") is False


@pytest.mark.parametrize("symbol", ["", "   ", "api.routes.", "a.b.c-d", "x.for", None, 42])
def test_verify_rejects_malformed_symbols(db, repo, symbol):
    assert verify_citation(db, repo.id, "api/routes.py", 1, 24, symbol) is False


def test_verify_non_python_file_ignores_comments_and_strings(db, repo):
    assert not verify_citation(db, repo.id, "web/app.js", 1, 2, "renderPlan")
    assert not verify_citation(db, repo.id, "web/app.js", 3, 3, "renderPlan")  # renderPlans
    assert verify_citation(db, repo.id, "web/app.js", 3, 3, "renderPlans")


def test_verify_untokenizable_python_verifies_nothing(db, repo):
    # Graph symbols only come from Python that parses; a guess here could pass a name that sits
    # in a docstring or comment (review of !9).
    assert not verify_citation(db, repo.id, "broken.py", 2, 2, "helper")
    assert not verify_citation(db, repo.id, "broken.py", 3, 3, "helper2")
    assert get_lines(db, repo.id, "broken.py", 2, 2) == ["    helper()"]


JS = """function render() {
  /* renderPlan is only
     mentioned in this block comment */
  const html = `
    renderPlan in a template literal
  `;
  this.#count += 1;
  return renderPlans(html);  // renderPlan in a line comment
}
"""


@pytest.mark.parametrize(("start", "end"), [(2, 3), (4, 6), (9, 9)])
def test_fallback_ignores_block_comments_template_literals_and_line_comments(db, repo, start, end):
    add_file(db, repo.id, "web/render.js", JS)
    assert not verify_citation(db, repo.id, "web/render.js", start, end, "renderPlan")


def test_fallback_uses_the_files_comment_syntax(db, repo):
    add_file(db, repo.id, "web/render.js", JS)
    # `#` is not a comment in JS, so a private field still counts.
    assert verify_citation(db, repo.id, "web/render.js", 7, 7, "count")
    assert verify_citation(db, repo.id, "web/render.js", 8, 8, "renderPlans")
    add_file(db, repo.id, "deploy.sh", "run_tests  # then deploy_all\ndeploy_all // here\n")
    assert not verify_citation(db, repo.id, "deploy.sh", 1, 1, "deploy_all")
    assert verify_citation(db, repo.id, "deploy.sh", 2, 2, "deploy_all")  # `//` is not a comment


def test_repeat_checks_send_no_file_content(db, repo):
    statements = []
    engine = db.get_bind()

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        assert verify_citation(db, repo.id, "api/routes.py", 5, 5, "create_plan")
        first = [s for s in statements if "content" in s]
        statements.clear()
        assert verify_citation(db, repo.id, "api/routes.py", 13, 14, "replan")
        assert not verify_citation(db, repo.id, "api/routes.py", 6, 6, "delete_plan")
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(first) == 1  # the miss loads the text once
    assert statements and not any("content" in s for s in statements)


def test_cache_is_keyed_on_the_content_hash_and_holds_no_source_text(db, repo):
    f = add_file(db, repo.id, "svc.py", "def old_name():\n    pass\n")
    db.commit()
    assert verify_citation(db, repo.id, "svc.py", 1, 1, "old_name")
    new = "def new_name():\n    pass\n"
    f.content, f.sha256 = new, hashlib.sha256(new.encode()).hexdigest()
    db.commit()
    assert verify_citation(db, repo.id, "svc.py", 1, 1, "new_name")
    assert not verify_citation(db, repo.id, "svc.py", 1, 1, "old_name")
    for index in citations._index_cache.values():
        values = [index.line_count, index.is_python, index.main_lines,
                  *(index.names or {}).values()]  # fmt: skip
        assert not any(isinstance(v, str) for v in values)
