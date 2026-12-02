"""
Unit tests for parsing the upload fallback (docs/design-rag.md §8.1, §8.2;
§16: zip validation, zip uploads for every type, and `source_ref` stable
under re-zipping).

Run with:
    cd tests/unit && pytest test_rag_uploads.py -v
"""

from __future__ import annotations

import hashlib
import io
import pathlib
import stat
import struct
import zipfile

import pytest

from app.services.rag.uploads import (
    UploadRejected,
    manifest_source_ref,
    parse_folder,
    parse_single_file,
    parse_zip,
)

_ROOT = pathlib.Path(__file__).parents[2]
PDF = b"%PDF-1.4\n%fake but magic-correct\n"
HTML = b"<html><body><h1>Syllabus</h1></body></html>"


def _zip(entries, method=zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", method) as z:
        for entry in entries:
            if isinstance(entry, zipfile.ZipInfo):
                z.writestr(entry, b"target.md")
            else:
                name, data = entry
                z.writestr(name, data)
    return buf.getvalue()


def _rejected(code, fn, *args, **kwargs):
    with pytest.raises(UploadRejected) as exc:
        fn(*args, **kwargs)
    assert exc.value.code == code
    return exc.value


# ---------------------------------------------------------------------------
# Zip uploads for every type
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rtype", ["syllabus", "schedule"])
def test_web_zip_with_one_html_keeps_its_archive_path(rtype):
    data = _zip(
        [
            ("eval/sample_data/web/syllabus.html", HTML),
            ("eval/sample_data/web/style.css", b"h1{}"),
            ("eval/sample_data/web/", b""),  # directory entry: not a file
        ]
    )
    parsed = parse_zip(rtype, data)
    [f] = parsed.files
    assert (f.path, f.content_type, f.data) == (
        "eval/sample_data/web/syllabus.html",
        "text/html",
        HTML,
    )
    assert f.sha256 == hashlib.sha256(HTML).hexdigest() and f.size == len(HTML)
    assert parsed.skipped == {"unsupported_type": 1}
    assert parsed.total_bytes == len(HTML)


@pytest.mark.parametrize(
    "entries",
    [
        [("notes.md", b"x")],
        [("a.html", HTML), ("b.htm", HTML)],
    ],
)
def test_web_zip_without_exactly_one_html_is_rejected(entries):
    _rejected("html_count", parse_zip, "syllabus", _zip(entries))


def test_repository_zip_keeps_md_and_pdf_and_counts_the_rest():
    data = _zip(
        [
            ("repo/p2/instructions.md", b"# P2"),
            ("repo/p2/README.MD", b"# Readme"),
            ("repo/l10/slides.pdf", PDF),
            ("repo/p2/main.py", b"print()"),
            ("repo/p2/img.png", b"\x89PNG"),
            ("repo/old.zip", b"PK"),
            ("__MACOSX/repo/p2/._instructions.md", b"\x00\x05"),
            ("repo/p2/._notes.md", b"\x00\x05"),
        ]
    )
    parsed = parse_zip("repository", data)
    assert [(f.path, f.content_type) for f in parsed.files] == [
        ("repo/l10/slides.pdf", "application/pdf"),
        ("repo/p2/README.MD", "text/markdown"),
        ("repo/p2/instructions.md", "text/markdown"),
    ]
    assert parsed.skipped == {
        "unsupported_type": 2,
        "nested_archive": 1,
        "os_metadata": 2,
    }


def test_repository_zip_without_md_or_pdf_is_rejected():
    _rejected("no_supported_files", parse_zip, "repository", _zip([("a.py", b"x")]))


def test_eval_zips_built_from_the_repo_root_store_real_paths():
    # §8.2: zip -X -r eval-repo.zip eval/sample_data/repo (from the repo root)
    repo = sorted((_ROOT / "eval/sample_data/repo").rglob("*"))
    entries = [(str(p.relative_to(_ROOT)), p.read_bytes()) for p in repo if p.is_file()]
    parsed = parse_zip("repository", _zip(entries))
    paths = [f.path for f in parsed.files]
    assert "eval/sample_data/repo/p2-buzzer/docs/realtime.md" in paths
    assert "eval/sample_data/repo/lecture-10/slides.pdf" in paths
    assert all(p.startswith("eval/sample_data/repo/") for p in paths)

    web = _ROOT / "eval/sample_data/web/syllabus.html"
    [f] = parse_zip(
        "syllabus", _zip([("eval/sample_data/web/syllabus.html", web.read_bytes())])
    ).files
    assert f.path == "eval/sample_data/web/syllabus.html"


# ---------------------------------------------------------------------------
# source_ref (§8.1)
# ---------------------------------------------------------------------------


def test_source_ref_is_stable_under_rezipping():
    entries = [
        ("r/b.md", b"bee"),
        ("r/a.md", b"ay"),
        ("r/c.pdf", PDF),
        ("r/x.txt", b"x"),
    ]
    first = parse_zip("repository", _zip(entries, zipfile.ZIP_DEFLATED))
    second = parse_zip("repository", _zip(entries[::-1], zipfile.ZIP_STORED))
    assert first.source_ref == second.source_ref
    folder = parse_folder("repository", [(n, d) for n, d in entries])
    assert folder.source_ref == first.source_ref


def test_source_ref_is_the_sorted_manifest_hash():
    parsed = parse_zip("repository", _zip([("b.md", b"2"), ("a.md", b"1")]))
    manifest = "".join(
        f"{hashlib.sha256(d).hexdigest()}  {p}\n"
        for p, d in [("a.md", b"1"), ("b.md", b"2")]
    )
    assert parsed.source_ref == hashlib.sha256(manifest.encode()).hexdigest()
    assert manifest_source_ref(parsed.files) == parsed.source_ref


def test_source_ref_changes_with_content_or_path():
    base = parse_zip("repository", _zip([("a.md", b"1")])).source_ref
    assert parse_zip("repository", _zip([("a.md", b"2")])).source_ref != base
    assert parse_zip("repository", _zip([("A.md", b"1")])).source_ref != base


# ---------------------------------------------------------------------------
# Zip safety (§8.2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "../evil.md",
        "repo/../../evil.md",
        "/etc/evil.md",
        "repo\\evil.md",
        "C:evil.md",
        "c:/evil.md",
        "repo/./a.md",
        "repo//a.md",
        "repo/a\nb.md",
        "repo/a\x1f.md",  # (zipfile itself cuts names at NUL, so \x00 never arrives)
    ],
)
def test_unsafe_paths_reject_the_whole_upload(name):
    data = _zip([("repo/ok.md", b"ok"), (name, b"x")])
    _rejected("unsafe_path", parse_zip, "repository", data)


def test_unsafe_path_rejected_even_when_its_type_would_be_skipped():
    _rejected(
        "unsafe_path",
        parse_zip,
        "repository",
        _zip([("ok.md", b"1"), ("../x.py", b"")]),
    )


def test_symlink_entries_are_skipped():
    link = zipfile.ZipInfo("repo/secret.md")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    parsed = parse_zip("repository", _zip([("repo/ok.md", b"ok"), link]))
    assert [f.path for f in parsed.files] == ["repo/ok.md"]
    assert parsed.skipped == {"symlink": 1}


def test_entry_count_is_capped():
    entries = [(f"r/{i}.txt", b"") for i in range(5)] + [("r/a.md", b"x")]
    _rejected("too_many_entries", parse_zip, "repository", _zip(entries), max_entries=5)
    assert len(parse_zip("repository", _zip(entries), max_entries=6).files) == 1


def test_file_and_total_sizes_are_capped():
    data = _zip([("a.md", b"x" * 11)])
    _rejected("file_too_large", parse_zip, "repository", data, max_file_bytes=10)
    data = _zip([("a.md", b"x" * 8), ("b.md", b"y" * 8)])
    _rejected("total_too_large", parse_zip, "repository", data, max_total_bytes=15)
    assert parse_zip("repository", data, max_total_bytes=16).total_bytes == 16


def _patch_declared_size(data: bytes, size: int) -> bytes:
    buf = bytearray(data)
    struct.pack_into("<I", buf, buf.rfind(b"PK\x01\x02") + 24, size)
    return bytes(buf)


def test_declared_size_larger_than_actual_is_rejected():
    data = _patch_declared_size(_zip([("a.md", b"0123456789" * 100)]), 5000)
    _rejected("size_mismatch", parse_zip, "repository", data)


def test_declared_size_smaller_than_actual_is_rejected():
    # zipfile stops at the declared size, so the CRC check fails: a zip bomb
    # that understates its size never decompresses past what it declares.
    data = _patch_declared_size(_zip([("a.md", b"0" * 100_000)]), 100)
    _rejected("bad_entry", parse_zip, "repository", data)


def test_declared_size_over_the_cap_is_rejected_before_reading():
    data = _patch_declared_size(_zip([("a.md", b"x")]), 10**9)
    _rejected("file_too_large", parse_zip, "repository", data)


@pytest.mark.parametrize("data", [b"", b"not a zip", PDF])
def test_non_zip_is_rejected(data):
    _rejected("bad_zip", parse_zip, "repository", data)


def test_encrypted_entries_are_rejected():
    data = bytearray(_zip([("a.md", b"x")], zipfile.ZIP_STORED))
    for sig, flag_at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = data.find(sig)
        struct.pack_into("<H", data, i + flag_at, 0x1)
    _rejected("encrypted", parse_zip, "repository", bytes(data))


def test_duplicate_paths_are_rejected_but_case_variants_are_kept():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.md", b"1")
        with pytest.warns(UserWarning):
            z.writestr("a.md", b"2")
    _rejected("duplicate_path", parse_zip, "repository", buf.getvalue())
    parsed = parse_zip("repository", _zip([("README.md", b"1"), ("readme.md", b"2")]))
    assert len(parsed.files) == 2


def test_pdfs_must_start_with_the_magic():
    _rejected("not_a_pdf", parse_zip, "repository", _zip([("a.pdf", b"<html>")]))


def test_long_paths_are_skipped():
    long_name = "r/" + "d" * 600 + ".md"
    parsed = parse_zip("repository", _zip([(long_name, b"x"), ("r/a.md", b"y")]))
    assert [f.path for f in parsed.files] == ["r/a.md"]
    assert parsed.skipped == {"path_too_long": 1}


# ---------------------------------------------------------------------------
# Single files and folders
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rtype", "name", "data", "content_type"),
    [
        ("syllabus", "syllabus.html", HTML, "text/html"),
        ("schedule", "SCHEDULE.HTM", HTML, "text/html"),
        ("repository", "notes.md", b"# x", "text/markdown"),
        ("repository", "slides.pdf", PDF, "application/pdf"),
        ("repository", "C:\\fakepath\\notes.md", b"# x", "text/markdown"),
    ],
)
def test_single_file_stores_its_name_only(rtype, name, data, content_type):
    parsed = parse_single_file(rtype, name, data)
    [f] = parsed.files
    expected = name.replace("\\", "/").rsplit("/", 1)[-1]
    assert (f.path, f.content_type) == (expected, content_type)
    assert parsed.skipped == {}


@pytest.mark.parametrize(
    ("rtype", "name", "code"),
    [
        ("syllabus", "notes.md", "bad_extension"),
        ("repository", "page.html", "bad_extension"),
        ("repository", "archive.zip", "bad_extension"),
        ("repository", "", "unsafe_path"),
        ("repository", "..", "unsafe_path"),
        ("repository", "a\x01.md", "unsafe_path"),
    ],
)
def test_single_file_rejections(rtype, name, code):
    _rejected(code, parse_single_file, rtype, name, b"# x")


def test_single_file_size_and_pdf_checks():
    _rejected(
        "file_too_large",
        parse_single_file,
        "repository",
        "a.md",
        b"x" * 11,
        max_file_bytes=10,
    )
    _rejected("not_a_pdf", parse_single_file, "repository", "a.pdf", b"nope")


def test_folder_upload_keeps_browser_paths():
    parsed = parse_folder(
        "repository",
        [("repo/p2-buzzer/instructions.md", b"# P2"), ("repo/p2-buzzer/x.js", b"")],
    )
    assert [f.path for f in parsed.files] == ["repo/p2-buzzer/instructions.md"]
    assert parsed.skipped == {"unsupported_type": 1}


def test_folder_upload_is_for_repositories_only():
    _rejected("folder_not_allowed", parse_folder, "syllabus", [("web/a.html", HTML)])


def test_folder_upload_applies_the_same_safety_rules():
    _rejected("unsafe_path", parse_folder, "repository", [("../a.md", b"x")])
    _rejected(
        "too_many_entries",
        parse_folder,
        "repository",
        [(f"{i}.md", b"x") for i in range(3)],
        max_entries=2,
    )


def test_unknown_resource_type_is_rejected():
    _rejected("bad_type", parse_zip, "wiki", _zip([("a.md", b"x")]))
