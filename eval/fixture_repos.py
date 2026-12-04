"""Ingest an eval fixture repo into a database the way the worker will, without HTTP.

    folder -> zip -> app.ingest.unzip.read_zip -> app.ingest.scrub.scrub_files -> repo_files
           -> graph -> app.ai.pipeline.run_model_stages (naming + questions)

GRAPH STAND-IN: Ben's extractor (B-5) is not on main yet, so the graph is built from a
hand-written key in the workplan 4.5 format (fixtures/answer_keys/*.json, or eval/graphs/*.json
for the security fixture), with each symbol's line range read by `ast` from the scrubbed file.
That keeps these cases about question generation, not about the extractor. When B-5 lands,
replace `build_graph_from_key` with the real extractor call; nothing else changes.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import tempfile
import zipfile
from collections import deque
from pathlib import Path

from sqlalchemy.orm import Session

from app import models as m
from app.ai.pipeline import run_model_stages
from app.ai.provider import ModelProvider
from app.graph.citations import split_lines
from app.ingest.scrub import scrub_files
from app.ingest.unzip import read_zip

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
EVAL = ROOT / "eval"

# name -> where its files, its graph key and its optional assignment spec come from
REPOS: dict[str, dict] = {
    "qna-63": {
        "dir": FIXTURES / "repos" / "qna-63",
        "key": FIXTURES / "answer_keys" / "qna-63.json",
        "spec": None,
    },
    "security_repo": {
        "build": FIXTURES
        / "security_repo"
        / "build.py",  # generated: secrets planted at runtime
        "key": EVAL / "graphs" / "security_repo.json",
        "spec": "assignment_spec.md",
    },
    # c07 / c08 slot in here once Vincent's and Saeed's test repos and keys are committed.
}

KIND = {"function": m.SymbolKind.function, "method": m.SymbolKind.method,
        "class": m.SymbolKind.klass}  # fmt: skip


def _zip_folder(folder: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(folder).as_posix())
    return buf.getvalue()


def _source_folder(spec: dict, workdir: Path) -> Path:
    if "dir" in spec:
        return spec["dir"]
    loader = importlib.util.spec_from_file_location(
        "security_fixture_build", spec["build"]
    )
    module = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(module)
    return Path(module.build(workdir / "repo")["root"])


def ast_symbols(path: str, content: str) -> dict[str, tuple[str, int, int]]:
    """qualname -> (kind, start, end): top-level functions and classes, methods, and a
    module-level ``if __name__ == "__main__":`` block (workplan F4)."""
    module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
    found: dict[str, tuple[str, int, int]] = {}
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return found
    for node in tree.body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            found[f"{module}.{node.name}"] = ("function", node.lineno, node.end_lineno)
        elif isinstance(node, ast.ClassDef):
            found[f"{module}.{node.name}"] = ("class", node.lineno, node.end_lineno)
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    found[f"{module}.{node.name}.{item.name}"] = (
                        "method", item.lineno, item.end_lineno)  # fmt: skip
        elif isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            found[f"{module}.__main__"] = ("function", node.lineno, node.end_lineno)
    return found


def build_graph_from_key(
    db: Session, repo: m.Repo, files: dict[str, m.RepoFile], key: dict
) -> int:
    """GRAPH STAND-IN (see module docstring). Returns the number of features."""
    where: dict[str, tuple] = {}
    for path, row in files.items():
        if path.endswith(".py"):
            for qual, info in ast_symbols(path, row.content).items():
                where[qual] = (row, *info)
    entries = {e["qualname"]: e for e in key["entry_points"]}
    wanted = (
        set(entries)
        | {e["caller"] for e in key["edges"]}
        | {e["callee"] for e in key["edges"]}
    )
    syms: dict[str, m.Symbol] = {}
    for qual in sorted(wanted & where.keys()):
        row, kind, start, end = where[qual]
        entry = entries.get(qual)
        syms[qual] = m.Symbol(
            repo_id=repo.id, file_id=row.id, qualname=qual, kind=KIND[kind],
            start_line=start, end_line=end, is_entry_point=entry is not None,
            entry_kind=m.EntryKind(entry["kind"]) if entry else None,
        )  # fmt: skip
    db.add_all(syms.values())
    db.flush()
    out: dict[str, list[str]] = {}
    for e in key["edges"]:
        if e["caller"] in syms and e["callee"] in syms:
            db.add(m.CallEdge(repo_id=repo.id, caller_id=syms[e["caller"]].id,
                              callee_id=syms[e["callee"]].id, callee_text=e["callee"],
                              resolved=True, call_line=e["line"]))  # fmt: skip
            # A class callee ("instantiates") joins the feature; its body is not followed below.
            out.setdefault(e["caller"], []).append(e["callee"])
    features = 0
    for qual in entries:
        if qual not in syms:
            continue
        feature = m.Feature(repo_id=repo.id, entry_symbol_id=syms[qual].id)
        db.add(feature)
        db.flush()
        depth = {qual: 0}
        queue = deque([qual])
        while queue:
            cur = queue.popleft()
            if syms[cur].kind == m.SymbolKind.klass:
                continue  # class bodies are not traversed (answer-key convention)
            for nxt in out.get(cur, []):
                if nxt not in depth:
                    depth[nxt] = depth[cur] + 1
                    queue.append(nxt)
        db.add_all(m.FeatureSymbol(feature_id=feature.id, symbol_id=syms[q].id, depth=d)
                   for q, d in depth.items())  # fmt: skip
        features += 1
    db.flush()
    return features


def ingest(db: Session, name: str, provider: ModelProvider) -> m.Repo:
    """Create user, course and repo, ingest fixture `name` and run the model stages."""
    spec = REPOS[name]
    user = m.User(username=f"eval-{name}", password_hash="x", role=m.Role.student,
                  display_name="Eval student")  # fmt: skip
    course = m.Course(
        code="CS639", term=f"eval {name}", name="eval"
    )  # (code, term) is unique
    db.add_all([user, course])
    db.flush()
    repo = m.Repo(
        owner_id=user.id, course_id=course.id, name=name, status=m.RepoStatus.parsing
    )
    db.add(repo)
    db.flush()

    with tempfile.TemporaryDirectory(prefix="viva-eval-") as tmp:
        entries = read_zip(io.BytesIO(_zip_folder(_source_folder(spec, Path(tmp)))))
    texts = {e.path: t for e in entries if (t := e.text) is not None}
    scrubbed = scrub_files(texts)
    files: dict[str, m.RepoFile] = {}
    for path, result in scrubbed.items():
        content = result.content
        files[path] = m.RepoFile(
            repo_id=repo.id, path=path, content=content,
            sha256=hashlib.sha256(content.encode()).hexdigest(),
            line_count=len(split_lines(content)), redaction_count=result.redaction_count,
        )  # fmt: skip
    db.add_all(files.values())
    repo.file_count = len(files)
    db.flush()
    if spec["spec"] and spec["spec"] in files:
        db.add(m.AssignmentSpec(repo_id=repo.id, filename=spec["spec"],
                                content=files[spec["spec"]].content))  # fmt: skip

    key = json.loads(Path(spec["key"]).read_text(encoding="utf-8"))
    build_graph_from_key(db, repo, files, key)
    repo.status = m.RepoStatus.ready
    db.flush()
    run_model_stages(db, repo.id, provider=provider)
    db.commit()
    return repo
