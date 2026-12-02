"""B-4 unzip: spec limits (20 MB, 2,000 files) plus F9 (100 MB uncompressed, no symlinks, no
`..` or absolute paths). Zips are built in memory; small limits stand in for the real ones."""

import hashlib
import io
import stat
import zipfile

import pytest

from app.ingest.unzip import Limits, UnzipError, read_zip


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
