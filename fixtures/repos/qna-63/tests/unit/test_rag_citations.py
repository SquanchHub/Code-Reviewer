"""
Unit tests for per-chunk citation metadata and build_citation
(docs/design-rag.md §9.1, §9.2; §16: build_citation for every type,
including Text-Fragment encoding of "-", ",", "&", spaces and non-ASCII).

Run with:
    cd tests/unit && pytest test_rag_citations.py -v
"""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from app.services.rag.chunking import Chunk
from app.services.rag.citations import (
    build_citation,
    encode_fragment_text,
    file_chunk_metadata,
    qa_chunk_metadata,
)

FRONTEND = "https://qna.example.edu"
GITLAB = "git.doit.wisc.edu"
SHA = "<PLACEHOLDER>"


def _resource(type_, origin, url=None, project_path=None, id_=11):
    return SimpleNamespace(
        id=id_, type=type_, origin=origin, url=url, project_path=project_path
    )


def _meta(resource, path, chunk, fragment=None, source_ref=SHA):
    return file_chunk_metadata(
        course_id=3,
        profile_id=5,
        run_id=8,
        resource=resource,
        snapshot_id=21,
        source_ref=source_ref,
        file_path=path,
        chunk=chunk,
        chunk_index=4,
        fragment=fragment,
        frontend_url=FRONTEND,
        gitlab_host=GITLAB,
    )


WEB_CHUNK = Chunk("Slip days waive the deduction.", "Syllabus > Late Policy", 100, 130)
MD_CHUNK = Chunk("## Run\nnpm test", "P2 > Run", 40, 55, line_start=12, line_end=40)
PDF_CHUNK = Chunk("Tokenization", "page 3", 0, 12, page=3)


# ---------------------------------------------------------------------------
# Fragment encoding
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "encoded"),
    [
        ("Late-policy", "Late%2Dpolicy"),
        ("a, b", "a%2C%20b"),
        ("slip & days", "slip%20%26%20days"),
        ("café — ok", "caf%C3%A9%20%E2%80%94%20ok"),
        ("50% #1?", "50%25%20%231%3F"),
        ("under_score.dot~", "under_score.dot~"),
    ],
)
def test_fragment_text_encoding(text, encoded):
    assert encode_fragment_text(text) == encoded


# ---------------------------------------------------------------------------
# build_citation, every type and origin (§9.2)
# ---------------------------------------------------------------------------


def test_web_url_origin_opens_a_text_fragment():
    meta = _meta(
        _resource("syllabus", "url", url="https://cs.example.edu/syllabus.html#top"),
        None,
        WEB_CHUNK,
        fragment=("Slip days, waive", "the late-deduction"),
    )
    c = build_citation(meta)
    assert c["target_kind"] == "external"
    assert c["source_url"] == "https://cs.example.edu/syllabus.html"
    assert c["open_url"] == (
        "https://cs.example.edu/syllabus.html"
        "#:~:text=Slip%20days%2C%20waive,the%20late%2Ddeduction"
    )
    assert c["location"] == {
        "label": "§ Syllabus > Late Policy",
        "view": "text",
        "frag_start": "Slip days, waive",
        "frag_end": "the late-deduction",
    }


def test_web_single_snippet_and_fallback():
    resource = _resource("schedule", "url", url="https://cs.example.edu/s")
    single = build_citation(_meta(resource, None, WEB_CHUNK, ("Week 1", None)))
    assert single["open_url"] == "https://cs.example.edu/s#:~:text=Week%201"
    fallback = build_citation(_meta(resource, None, WEB_CHUNK, None))
    assert fallback["open_url"] == "https://cs.example.edu/s"


def test_web_upload_is_an_app_file_with_an_unencoded_identifier():
    path = "eval/sample_data/web/syllabus.html"
    meta = _meta(_resource("syllabus", "upload"), path, WEB_CHUNK, ("Slip days", None))
    c = build_citation(meta)
    assert c["target_kind"] == "app_file"
    assert "open_url" not in c
    assert c["source_url"] == f"{FRONTEND}/api/courses/3/rag/resources/11/files/{path}"
    assert c["location"]["view"] == "text"
    assert c["location"]["frag_start"] == "Slip days"


def test_repo_markdown_url_origin_links_pinned_lines():
    resource = _resource("repository", "url", project_path="cs/p3/qna 63")
    c = build_citation(_meta(resource, "docs/My Notes#1.md", MD_CHUNK))
    blob = f"https://{GITLAB}/cs/p3/qna%2063/-/blob/{SHA}/docs/My%20Notes%231.md"
    assert c == {
        "source_url": blob,
        "target_kind": "external",
        "open_url": f"{blob}?plain=1#L12-40",
        "location": {
            "label": "lines 12–40",
            "view": "lines",
            "line_start": 12,
            "line_end": 40,
        },
    }


def test_repo_markdown_single_line_anchor():
    resource = _resource("repository", "url", project_path="g/p")
    chunk = Chunk("x", "", 0, 1, line_start=5, line_end=5)
    c = build_citation(_meta(resource, "a.md", chunk))
    assert c["open_url"].endswith("/-/blob/" + SHA + "/a.md?plain=1#L5")
    assert c["location"]["label"] == "line 5"


def test_repo_pdf_url_origin_links_the_raw_page():
    resource = _resource("repository", "url", project_path="g/p")
    c = build_citation(_meta(resource, "lecture-10/slides.pdf", PDF_CHUNK))
    raw = f"https://{GITLAB}/g/p/-/raw/{SHA}/lecture-10/slides.pdf"
    assert (c["source_url"], c["open_url"]) == (raw, f"{raw}#page=3")
    assert c["location"] == {"label": "page 3", "view": "pdf", "page": 3}


@pytest.mark.parametrize(
    ("path", "chunk", "view"),
    [
        ("repo/p2/instructions.md", MD_CHUNK, "lines"),
        ("repo/l10/slides.pdf", PDF_CHUNK, "pdf"),
    ],
)
def test_repo_upload_is_an_app_file(path, chunk, view):
    c = build_citation(_meta(_resource("repository", "upload"), path, chunk))
    assert c["target_kind"] == "app_file" and "open_url" not in c
    assert c["source_url"].endswith(f"/rag/resources/11/files/{path}")
    assert c["location"]["view"] == view


def test_historical_qa_is_a_thread():
    meta = qa_chunk_metadata(
        course_id=3,
        profile_id=5,
        run_id=8,
        source_ref="2:abc",
        question_id=77,
        title="When is P3 due?",
        text="Q: When is P3 due?\nA: Oct 27.",
        key_window=1,
        frontend_url=FRONTEND,
    )
    c = build_citation(meta)
    assert c == {
        "source_url": f"{FRONTEND}/student/questions/77",
        "target_kind": "thread",
        "location": {"label": "", "question_id": 77},
    }


def test_eval_identifier_contains_the_stored_path():
    path = "eval/sample_data/repo/p2-buzzer/docs/realtime.md"
    meta = _meta(_resource("repository", "upload"), path, MD_CHUNK)
    assert path in build_citation(meta)["source_url"]
    assert path in meta["source_url"]


# ---------------------------------------------------------------------------
# Metadata (§9.1)
# ---------------------------------------------------------------------------


def _scalars_only(meta):
    return all(isinstance(v, (str, int, float, bool)) for v in meta.values())


def test_web_metadata_keys():
    resource = _resource("syllabus", "url", url="https://cs.example.edu/s")
    meta = _meta(resource, None, WEB_CHUNK, ("Slip days", None), source_ref="f" * 64)
    assert meta == {
        "course_id": 3,
        "profile_id": 5,
        "run_id": 8,
        "resource_id": 11,
        "resource_type": "syllabus",
        "origin": "url",
        "source_url": "https://cs.example.edu/s",
        "source_ref": "f" * 64,
        "snapshot_id": 21,
        "section_path": "Syllabus > Late Policy",
        "chunk_index": 4,
        "content_sha256": hashlib.sha256(WEB_CHUNK.text.encode()).hexdigest(),
        "vis_start": 100,
        "vis_end": 130,
        "frag_start": "Slip days",
    }


def test_file_metadata_per_type_omits_absent_keys():
    md = _meta(_resource("repository", "upload"), "a/b.md", MD_CHUNK)
    pdf = _meta(_resource("repository", "upload"), "a/b.PDF", PDF_CHUNK)
    assert md["resource_type"] == "repo_markdown" and pdf["resource_type"] == "repo_pdf"
    assert (md["line_start"], md["line_end"], md["file_path"]) == (12, 40, "a/b.md")
    assert pdf["page"] == 3 and "line_start" not in pdf
    for meta in (md, pdf):
        assert _scalars_only(meta)
        assert not {"vis_start", "frag_start", "frag_end", "question_id"} & meta.keys()


def test_qa_metadata_keys():
    meta = qa_chunk_metadata(
        course_id=3,
        profile_id=5,
        run_id=8,
        source_ref="2:abc",
        question_id=77,
        title="When is P3 due?",
        text="Q: x\nA: y",
        key_window=0,
        frontend_url=FRONTEND,
    )
    assert _scalars_only(meta)
    assert meta["resource_type"] == "historical_qa"
    assert meta["section_path"] == "When is P3 due?"
    assert (meta["question_id"], meta["pair_id"], meta["key_window"]) == (
        77,
        "qa-77",
        0,
    )
    assert meta["chunk_index"] == 0
    assert not {"resource_id", "snapshot_id", "file_path", "origin"} & meta.keys()


@pytest.mark.parametrize(
    ("resource", "path", "chunk"),
    [
        (_resource("repository", "upload"), "notes.txt", MD_CHUNK),
        (_resource("repository", "upload"), "a.md", PDF_CHUNK),  # no line range
        (_resource("repository", "url"), "a.md", MD_CHUNK),  # no project_path
        (_resource("syllabus", "url"), None, WEB_CHUNK),  # no url
        (_resource("syllabus", "upload"), None, WEB_CHUNK),  # no stored path
        (_resource("wiki", "upload"), "a.html", WEB_CHUNK),
    ],
)
def test_inconsistent_inputs_are_rejected(resource, path, chunk):
    with pytest.raises(ValueError):
        _meta(resource, path, chunk)


def test_identifier_path_is_verbatim_even_with_spaces_and_non_ascii():
    path = "repo/Week 1 notes/café#2.md"
    meta = _meta(_resource("repository", "upload"), path, MD_CHUNK)
    assert build_citation(meta)["source_url"].endswith(f"/files/{path}")
