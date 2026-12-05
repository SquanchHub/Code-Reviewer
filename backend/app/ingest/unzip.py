"""Safe reading of an uploaded repo zip (B-4, spec limits plus workplan F9).

`read_zip(source)` returns the files in memory and never writes to disk, so a hostile path
can't escape anywhere. `check_zip(source)` makes the same checks that need only the central
directory (everything below except the uncompressed total), for the upload endpoint.

They reject the whole upload (raise `UnzipError`, which the worker stores as
`repos.error.fatal` and the upload endpoint returns as a 400) when:

* the zip itself is over 20 MB, or isn't a zip;
* it holds more than 2,000 files (spec), or more than 10,000 entries of any kind, directories and
  skipped entries included, counted from the central directory before any entry is read (F16);
* the files add up to more than 100 MB uncompressed (counted while reading, so a zip whose
  headers lie about sizes is still stopped);
* any entry is a symlink, an absolute path, a drive path, contains `..`, a NUL, or is
  encrypted, or two entries have the same path;
* the archive is corrupt (bad CRC, bad local header, unsupported compression method, ...).

Skipped without counting: directories, `__MACOSX/` and `.DS_Store` (macOS metadata), and
anything under `.git/`. If every file sits under one top-level folder (as GitHub's "Download
ZIP" makes), that folder is stripped so paths and qualnames start at the repo root.
"""

from __future__ import annotations

import os
import stat
import zipfile
import zlib
from dataclasses import dataclass
from typing import BinaryIO

MB = 1024 * 1024
CHUNK = 64 * 1024


@dataclass(frozen=True)
class Limits:
    max_zip_bytes: int = 20 * MB
    max_files: int = 2000
    max_entries: int = 10_000
    max_total_bytes: int = 100 * MB


class UnzipError(ValueError):
    """The upload is rejected. `code` is stable snake_case; the message is shown to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ZipFileEntry:
    path: str
    data: bytes

    @property
    def text(self) -> str | None:
        return decode_text(self.data)


def decode_text(data: bytes) -> str | None:
    """UTF-8 text (BOM removed), or None for binary or non-UTF-8 files."""
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _size(source: str | os.PathLike | BinaryIO) -> int:
    if isinstance(source, (str, os.PathLike)):
        return os.path.getsize(source)
    pos = source.tell()
    source.seek(0, os.SEEK_END)
    size = source.tell()
    source.seek(pos)
    return size


# What zipfile raises on a corrupt archive or entry; all mean "not a valid zip" to the user.
# UnzipError is itself a ValueError, so it is re-raised before this tuple is tried.
CORRUPT = (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, zlib.error, EOFError,
           RuntimeError, OSError, ValueError)  # fmt: skip


def _bad_zip() -> UnzipError:
    return UnzipError("bad_zip", "The upload is not a valid zip file, or it is damaged.")


def _check_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    parts = name.replace("\\", "/").split("/")
    # zipfile cuts `filename` at the first NUL; `orig_filename` keeps the name as stored.
    if "\0" in info.orig_filename:
        raise UnzipError("unsafe_path", "The zip contains a file name with a NUL character.")
    if name.startswith(("/", "\\")) or (len(name) > 1 and name[1] == ":"):
        raise UnzipError("unsafe_path", f"The zip contains an absolute path: {name[:200]}")
    if ".." in parts:
        raise UnzipError("unsafe_path", f"The zip contains a '..' path: {name[:200]}")
    if stat.S_ISLNK(info.external_attr >> 16):
        raise UnzipError("symlink", f"The zip contains a symbolic link: {name[:200]}")
    if info.flag_bits & 0x1:
        raise UnzipError("encrypted", "The zip is password-protected; upload it without one.")
    return "/".join(p for p in parts if p not in ("", "."))


def _skipped(path: str) -> bool:
    parts = path.split("/")
    return parts[0] == "__MACOSX" or parts[-1] == ".DS_Store" or ".git" in parts[:-1]


def _open(source: str | os.PathLike | BinaryIO, limits: Limits) -> zipfile.ZipFile:
    size = _size(source)
    if size > limits.max_zip_bytes:
        raise UnzipError(
            "zip_too_large",
            f"The zip is {size / MB:.1f} MB; the limit is {limits.max_zip_bytes / MB:.0f} MB.",
        )
    try:
        return zipfile.ZipFile(source)
    except CORRUPT as exc:
        raise _bad_zip() from exc


def _scan(zf: zipfile.ZipFile, limits: Limits) -> list[tuple[str, zipfile.ZipInfo]]:
    """Every check that needs only the central directory; returns the files to read."""
    entries = zf.infolist()
    if len(entries) > limits.max_entries:  # directories and skipped entries count here too
        raise UnzipError(
            "too_many_entries",
            f"The zip has more than {limits.max_entries:,} entries (files and folders). "
            "Leave out folders such as node_modules, .venv or build output and try again.",
        )
    wanted: list[tuple[str, zipfile.ZipInfo]] = []
    seen: set[str] = set()
    for info in entries:
        path = _check_name(info)  # checked even for skipped and directory entries
        if info.is_dir() or not path or _skipped(path):
            continue
        if path in seen:
            raise UnzipError("duplicate_path", f"The zip has two entries named {path[:200]}")
        seen.add(path)
        wanted.append((path, info))
        if len(wanted) > limits.max_files:
            raise UnzipError(
                "too_many_files",
                f"The zip has more than {limits.max_files:,} files. Leave out folders such "
                "as node_modules, .venv or build output and try again.",
            )
    return wanted


def check_zip(source: str | os.PathLike | BinaryIO, limits: Limits = Limits()) -> int:
    """The checks `read_zip` makes before reading any entry: size, zip format, entry and file
    counts, unsafe or duplicate names. Used at upload (B-3) so most bad zips are refused with
    a message at once instead of failing later in the worker. Returns the number of files.
    The uncompressed-size cap needs the entries' data, so only `read_zip` can check it."""
    with _open(source, limits) as zf:
        return len(_scan(zf, limits))


def read_zip(source: str | os.PathLike | BinaryIO, limits: Limits = Limits()) -> list[ZipFileEntry]:
    with _open(source, limits) as zf:
        wanted = _scan(zf, limits)
        total = 0
        files: list[ZipFileEntry] = []
        for path, info in wanted:
            chunks = []
            try:
                with zf.open(info) as fh:
                    while chunk := fh.read(CHUNK):
                        total += len(chunk)
                        if total > limits.max_total_bytes:
                            raise UnzipError(
                                "too_large_uncompressed",
                                f"The files add up to more than "
                                f"{limits.max_total_bytes / MB:.0f} MB uncompressed.",
                            )
                        chunks.append(chunk)
            except UnzipError:
                raise
            except CORRUPT as exc:
                raise _bad_zip() from exc
            files.append(ZipFileEntry(path, b"".join(chunks)))

    return sorted(_strip_common_root(files), key=lambda f: f.path)


def _strip_common_root(files: list[ZipFileEntry]) -> list[ZipFileEntry]:
    if not files:
        return files
    tops = {f.path.split("/", 1)[0] for f in files}
    if len(tops) == 1 and all("/" in f.path for f in files):
        return [ZipFileEntry(f.path.split("/", 1)[1], f.data) for f in files]
    return files
