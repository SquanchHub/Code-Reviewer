"""B-4 unzip: spec limits (20 MB, 2,000 files) plus F9 (100 MB uncompressed, no symlinks, no
`..` or absolute paths). Zips are built in memory; small limits stand in for the real ones."""

import hashlib
import io
import stat
import zipfile

import pytest

from app.ingest.unzip import Limits, UnzipError, check_zip, read_zip


def make_zip(entries: dict[str, bytes], *, symlinks=(), encrypted=False) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if name in symlinks:
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(info, data)
    raw = bytearray(buf.getvalue())
    if encrypted:  # zipfile clears flag_bits on write, so set bit 0 in the headers directly
        for sig, offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
            at = raw.find(sig)
            while at != -1:
                raw[at + offset] |= 0x1
                at = raw.find(sig, at + 4)
    return io.BytesIO(bytes(raw))


def incompressible(n: int) -> bytes:
    return b"".join(hashlib.sha256(str(i).encode()).digest() for i in range(n // 32 + 1))[:n]


def code(exc_info) -> str:
    return exc_info.value.code


def test_reads_files_and_strips_a_single_top_folder():
    z = make_zip({
        "proj-main/app/main.py": b"print('hi')\n",
        "proj-main/README.md": b"# readme\n",
        "proj-main/logo.png": b"\x89PNG\r\n\x1a\n\0\0",
        "proj-main/docs/": b"",
        "__MACOSX/proj-main/._main.py": b"junk",
        "proj-main/.DS_Store": b"junk",
        "proj-main/.git/config": b"[core]\n",
    })  # fmt: skip
    files = read_zip(z)
    assert [f.path for f in files] == ["README.md", "app/main.py", "logo.png"]
    texts = {f.path: f.text for f in files}
    assert texts["app/main.py"] == "print('hi')\n"
    assert texts["logo.png"] is None  # binary


def test_keeps_paths_when_there_is_no_single_top_folder():
    files = read_zip(make_zip({"a.py": b"", "pkg/b.py": b""}))
    assert [f.path for f in files] == ["a.py", "pkg/b.py"]


def test_utf8_bom_removed_and_non_utf8_is_binary():
    files = {f.path: f.text for f in read_zip(make_zip({"a.py": b"\xef\xbb\xbfx = 1\n",
                                                         "b.py": b"caf\xe9\n"}))}  # fmt: skip
    assert files == {"a.py": "x = 1\n", "b.py": None}


def test_zip_over_size_limit():
    z = make_zip({"a.py": incompressible(5000)})
    with pytest.raises(UnzipError) as e:
        read_zip(z, Limits(max_zip_bytes=1000))
    assert code(e) == "zip_too_large" and "limit" in str(e.value)


def test_too_many_files():
    z = make_zip({f"f{i}.py": b"" for i in range(6)})
    assert len(read_zip(z, Limits(max_files=6))) == 6
    with pytest.raises(UnzipError) as e:
        read_zip(z, Limits(max_files=5))
    assert code(e) == "too_many_files"


def test_zip_bomb_stopped_by_uncompressed_total():
    z = make_zip({"a.txt": b"0" * 600, "b.txt": b"0" * 600})  # compresses to almost nothing
    with pytest.raises(UnzipError) as e:
        read_zip(z, Limits(max_total_bytes=1000))
    assert code(e) == "too_large_uncompressed"


@pytest.mark.parametrize(
    "name",
    ["../evil.py", "app/../../evil.py", "/etc/passwd", "C:/Windows/x.py", "..\\evil.py",
     "app\\..\\..\\evil.py", "ok/../../x"],
)  # fmt: skip
def test_unsafe_paths_rejected(name):
    with pytest.raises(UnzipError) as e:
        read_zip(make_zip({"fine.py": b"", name: b"x"}))
    assert code(e) == "unsafe_path"


def test_symlink_rejected():
    z = make_zip({"app/main.py": b"", "app/link": b"/etc/passwd"}, symlinks={"app/link"})
    with pytest.raises(UnzipError) as e:
        read_zip(z)
    assert code(e) == "symlink"


def test_unsafe_entries_rejected_even_inside_skipped_folders():
    with pytest.raises(UnzipError):
        read_zip(make_zip({"a.py": b"", ".git/hooks/x": b""}, symlinks={".git/hooks/x"}))


def test_encrypted_entry_rejected():
    with pytest.raises(UnzipError) as e:
        read_zip(make_zip({"a.py": b"x"}, encrypted=True))
    assert code(e) == "encrypted"


def test_duplicate_paths_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf, pytest.warns(UserWarning):
        zf.writestr("a.py", b"1")
        zf.writestr("a.py", b"2")
    buf.seek(0)
    with pytest.raises(UnzipError) as e:
        read_zip(buf)
    assert code(e) == "duplicate_path"


def test_not_a_zip():
    with pytest.raises(UnzipError) as e:
        read_zip(io.BytesIO(b"this is not a zip"))
    assert code(e) == "bad_zip"


def test_reads_from_a_path(tmp_path):
    p = tmp_path / "upload.zip"
    p.write_bytes(make_zip({"a.py": b"x = 1\n"}).getvalue())
    assert [f.path for f in read_zip(p)] == ["a.py"]


# ---------------------------------------------------------------- review of !11 (regressions)


def _patched(data: bytes, offset: int, value: int) -> io.BytesIO:
    raw = bytearray(data)
    raw[offset] = value
    return io.BytesIO(bytes(raw))


def _data_offset(raw: bytes) -> int:
    """Where the first entry's compressed data starts (after its local header)."""
    name_len, extra_len = int.from_bytes(raw[26:28], "little"), int.from_bytes(raw[28:30], "little")
    return 30 + name_len + extra_len


def _flip_data_byte(raw: bytes) -> io.BytesIO:
    at = _data_offset(raw) + 2
    return _patched(raw, at, raw[at] ^ 0xFF)


CORRUPTIONS = {
    "damaged data": _flip_data_byte,
    "unknown compression method": lambda raw: _patched(raw, raw.find(b"PK\x01\x02") + 10, 99),
    "bad local header": lambda raw: _patched(raw, 0, ord("X")),
    "truncated": lambda raw: io.BytesIO(raw[:-30]),
}  # fmt: skip


@pytest.mark.parametrize("name", list(CORRUPTIONS))
def test_corrupt_zip_is_a_clean_rejection(name):
    raw = make_zip({"a.py": b"print(1)\n" * 50}).getvalue()
    with pytest.raises(UnzipError) as e:
        read_zip(CORRUPTIONS[name](raw))
    assert code(e) == "bad_zip"


def test_nul_in_a_stored_name_is_rejected():
    # zipfile cuts `filename` at the NUL, so `a.py<NUL>secret.env` would read as `a.py`.
    raw = make_zip({"a.pyXsecret.env": b"x"}).getvalue().replace(b"a.pyX", b"a.py\0")
    with pytest.raises(UnzipError) as e:
        read_zip(io.BytesIO(raw))
    assert code(e) == "unsafe_path"


def test_entry_cap_counts_folders_and_skipped_entries():
    # 2 files, plus 3 folders and 2 macOS metadata entries: 7 entries in the central directory.
    z = make_zip({"a/": b"", "b/": b"", "c/": b"", "__MACOSX/a": b"", "__MACOSX/b": b"",
                  "a/x.py": b"", "b/y.py": b""})  # fmt: skip
    assert len(read_zip(z, Limits(max_files=2, max_entries=7))) == 2
    with pytest.raises(UnzipError) as e:
        read_zip(z, Limits(max_files=2, max_entries=6))
    assert code(e) == "too_many_entries"


def test_default_limits_match_spec_and_f16():
    assert (Limits().max_files, Limits().max_entries) == (2000, 10_000)


# --- check_zip (B-3 upload): the central-directory checks, without reading entries ----------


def test_check_zip_counts_files_like_read_zip():
    z = make_zip({"r/a.py": b"x", "r/b/c.py": b"y", "r/.DS_Store": b"", "__MACOSX/r/a.py": b""})
    assert check_zip(z) == 2
    z.seek(0)
    assert len(read_zip(z)) == 2


@pytest.mark.parametrize(
    ("entries", "limits", "expected"),
    [
        ({"a.py": b"1", "b.py": b"2", "c.py": b"3"}, Limits(max_files=2), "too_many_files"),
        ({"d/": b"", "e/": b"", "a.py": b"1"}, Limits(max_entries=2), "too_many_entries"),
        ({"../evil.py": b"1"}, Limits(), "unsafe_path"),
        ({"a.py": incompressible(5000)}, Limits(max_zip_bytes=1000), "zip_too_large"),
    ],
)
def test_check_zip_rejects_like_read_zip(entries, limits, expected):
    for fn in (check_zip, read_zip):
        with pytest.raises(UnzipError) as e:
            fn(make_zip(entries), limits)
        assert code(e) == expected


def test_check_zip_rejects_symlinks_encryption_and_non_zips():
    with pytest.raises(UnzipError) as e:
        check_zip(make_zip({"link": b"/etc/passwd"}, symlinks=("link",)))
    assert code(e) == "symlink"
    with pytest.raises(UnzipError) as e:
        check_zip(make_zip({"a.py": b"1"}, encrypted=True))
    assert code(e) == "encrypted"
    with pytest.raises(UnzipError) as e:
        check_zip(io.BytesIO(b"not a zip"))
    assert code(e) == "bad_zip"


def test_check_zip_leaves_the_uncompressed_total_to_read_zip():
    z = make_zip({"a.txt": b"0" * 600, "b.txt": b"0" * 600})
    limits = Limits(max_total_bytes=1000)
    assert check_zip(z, limits) == 2  # the data is never read here
    z.seek(0)
    with pytest.raises(UnzipError) as e:
        read_zip(z, limits)
    assert code(e) == "too_large_uncompressed"
