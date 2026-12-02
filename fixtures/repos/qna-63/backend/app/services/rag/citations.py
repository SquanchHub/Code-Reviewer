"""
Per-chunk citation metadata and citation targets (docs/design-rag.md §9.1, §9.2).

- `file_chunk_metadata` / `qa_chunk_metadata` build the flat metadata stored
  with each chunk in Chroma at ingestion. Values are scalars only, and a key
  with no value is left out, never None (Chroma rejects None, §8.6).
- `build_citation(meta)` turns that metadata into a citation target at answer
  time. It is pure: it reads nothing but `meta`, so the answer path never
  re-reads `rag_files` (§9.1).

Upload `source_url`s are identifiers, not links, and keep the stored path
unencoded so the harness's `expected_source in source_url` check matches
(§9.2). Percent-encoding is applied only inside real navigation URLs: GitLab
links and Text Fragments.
"""

from __future__ import annotations

import hashlib
from typing import Any, Protocol
from urllib.parse import quote, urldefrag

from ...config import settings
from .chunking import Chunk

WEB_TYPES = frozenset({"syllabus", "schedule"})
_REPO_TYPES_BY_EXT = {".md": "repo_markdown", ".pdf": "repo_pdf"}
_VIEW = {
    "syllabus": "text",
    "schedule": "text",
    "repo_markdown": "lines",
    "repo_pdf": "pdf",
}


def citation_view(resource_type: str) -> str:
    """How an app-served file of this type is shown: `text`, `lines` or `pdf`."""
    return _VIEW[resource_type]


class ResourceLike(Protocol):
    id: int
    type: str
    origin: str
    url: str | None
    project_path: str | None


def encode_fragment_text(text: str) -> str:
    """Percent-encode a Text Fragment snippet. Besides reserved characters,
    "-", "," and "&" are fragment syntax and must be encoded too."""
    return quote(text, safe="").replace("-", "%2D")


def fragment_directive(frag_start: str, frag_end: str | None = None) -> str:
    """The `:~:text=start[,end]` directive, without the leading "#"."""
    directive = ":~:text=" + encode_fragment_text(frag_start)
    if frag_end:
        directive += "," + encode_fragment_text(frag_end)
    return directive


def upload_identifier(
    frontend_url: str, course_id: int, resource_id: int, path: str
) -> str:
    return f"{frontend_url}/api/courses/{course_id}/rag/resources/{resource_id}/files/{path}"


def thread_url(frontend_url: str, question_id: int) -> str:
    return f"{frontend_url}/student/questions/{question_id}"


def _gitlab_url(
    host: str, project_path: str, commit_sha: str, path: str, kind: str
) -> str:
    return (
        f"https://{host}/{quote(project_path, safe='/')}/-/{kind}/"
        f"{commit_sha}/{quote(path, safe='/')}"
    )


def resource_type_for(resource_type: str, file_path: str | None) -> str:
    """The metadata `resource_type` (the names in eval/ground_truth.json)."""
    if resource_type in WEB_TYPES:
        return resource_type
    if resource_type == "repository" and file_path:
        ext = "." + file_path.rsplit(".", 1)[-1].lower() if "." in file_path else ""
        if ext in _REPO_TYPES_BY_EXT:
            return _REPO_TYPES_BY_EXT[ext]
    raise ValueError(f"no citation type for {resource_type!r} file {file_path!r}")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_chunk_metadata(
    *,
    course_id: int,
    profile_id: int,
    run_id: int,
    resource: ResourceLike,
    snapshot_id: int,
    source_ref: str,
    file_path: str | None,
    chunk: Chunk,
    chunk_index: int,
    fragment: tuple[str, str | None] | None = None,
    frontend_url: str | None = None,
    gitlab_host: str | None = None,
) -> dict[str, Any]:
    """Metadata for a chunk of a stored file (web page, markdown or PDF).

    `source_ref` is the snapshot's: for a cloned repository it is the commit
    SHA the GitLab links are pinned to. `fragment` is `text_fragment(...)`'s
    result for web chunks (None when no fragment could be formed).
    """
    frontend_url = frontend_url or settings.FRONTEND_URL
    gitlab_host = gitlab_host or settings.GITLAB_HOST
    rtype = resource_type_for(resource.type, file_path)

    if resource.origin == "upload":
        if not file_path:
            raise ValueError("an uploaded file needs its stored path")
        source_url = upload_identifier(frontend_url, course_id, resource.id, file_path)
    elif resource.origin == "url" and rtype in WEB_TYPES:
        if not resource.url:
            raise ValueError("a URL-origin page needs its URL")
        source_url = urldefrag(resource.url).url
    elif resource.origin == "url":
        if not resource.project_path or not file_path:
            raise ValueError("a cloned file needs its project path and file path")
        kind = "blob" if rtype == "repo_markdown" else "raw"
        source_url = _gitlab_url(
            gitlab_host, resource.project_path, source_ref, file_path, kind
        )
    else:
        raise ValueError(f"unknown origin {resource.origin!r}")

    meta: dict[str, Any] = {
        "course_id": course_id,
        "profile_id": profile_id,
        "run_id": run_id,
        "resource_id": resource.id,
        "resource_type": rtype,
        "origin": resource.origin,
        "source_url": source_url,
        "source_ref": source_ref,
        "snapshot_id": snapshot_id,
        "section_path": chunk.section_path,
        "chunk_index": chunk_index,
        "content_sha256": _sha256(chunk.text),
    }
    if file_path:
        meta["file_path"] = file_path
    if rtype in WEB_TYPES:
        meta["vis_start"], meta["vis_end"] = chunk.start, chunk.end
        if fragment is not None:
            meta["frag_start"] = fragment[0]
            if fragment[1]:
                meta["frag_end"] = fragment[1]
    elif rtype == "repo_markdown":
        if chunk.line_start is None or chunk.line_end is None:
            raise ValueError("a markdown chunk needs its line range")
        meta["line_start"], meta["line_end"] = chunk.line_start, chunk.line_end
    else:
        if chunk.page is None:
            raise ValueError("a PDF chunk needs its page")
        meta["page"] = chunk.page
    return meta


def qa_chunk_metadata(
    *,
    course_id: int,
    profile_id: int,
    run_id: int,
    source_ref: str,
    question_id: int,
    title: str,
    text: str,
    key_window: int,
    frontend_url: str | None = None,
) -> dict[str, Any]:
    """Metadata for one key window of a historical Q&A pair (§8.4). Every
    window of a pair shares `pair_id` and stores the full pair `text`."""
    return {
        "course_id": course_id,
        "profile_id": profile_id,
        "run_id": run_id,
        "resource_type": "historical_qa",
        "source_url": thread_url(frontend_url or settings.FRONTEND_URL, question_id),
        "source_ref": source_ref,
        "section_path": title,
        "chunk_index": key_window,
        "content_sha256": _sha256(text),
        "question_id": question_id,
        "pair_id": f"qa-{question_id}",
        "key_window": key_window,
    }


def build_citation(meta: dict[str, Any]) -> dict[str, Any]:
    """`{source_url, target_kind, open_url?, location}` for a chunk (§9.2).

    `open_url` is present only for external targets. `location` carries the
    `label` part for §6.1 and the fields a ticket or link needs.
    """
    rtype = meta["resource_type"]
    source_url = meta["source_url"]
    if rtype == "historical_qa":
        return {
            "source_url": source_url,
            "target_kind": "thread",
            "location": {"label": "", "question_id": meta["question_id"]},
        }

    location: dict[str, Any] = {"view": _VIEW[rtype]}
    anchor = ""
    if rtype in WEB_TYPES:
        section = meta.get("section_path", "")
        location["label"] = f"§ {section}" if section else ""
        if "frag_start" in meta:
            location["frag_start"] = meta["frag_start"]
            if "frag_end" in meta:
                location["frag_end"] = meta["frag_end"]
            anchor = "#" + fragment_directive(meta["frag_start"], meta.get("frag_end"))
    elif rtype == "repo_markdown":
        a, b = meta["line_start"], meta["line_end"]
        location.update(
            label=f"line {a}" if a == b else f"lines {a}–{b}", line_start=a, line_end=b
        )
        anchor = f"?plain=1#L{a}" if a == b else f"?plain=1#L{a}-{b}"
    else:
        location.update(label=f"page {meta['page']}", page=meta["page"])
        anchor = f"#page={meta['page']}"

    # Key order: label first, as callers display it first.
    location = {"label": location.pop("label"), **location}
    if meta.get("origin") == "url":
        return {
            "source_url": source_url,
            "target_kind": "external",
            "open_url": source_url + anchor,
            "location": location,
        }
    return {"source_url": source_url, "target_kind": "app_file", "location": location}
