"""
Parsing the upload fallback (docs/design-rag.md §8.1, §8.2). Pure functions:
no routes, no database, no disk.

- `parse_single_file`: the stored path is the file name only.
- `parse_zip`: any resource type; the stored path is the real path inside the
  archive, never rewritten.
- `parse_folder`: `webkitdirectory` uploads, repositories only; the browser's
  relative paths are stored as-is.

Every entry is read in memory with a bounded read, and nothing is extracted to
disk. Problems with the upload as a whole raise `UploadRejected` with a stable
`code` (the routes map it to 422). Its message never repeats a path from the
upload. Entries that are simply not ingested are skipped and counted by
reason in `skipped`.
"""

from __future__ import annotations

import hashlib
import io
import re
import stat
import zipfile
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from ...config import settings
from ...models.rag import FILE_PATH_MAX_CHARS

_KEPT_TYPES = {
    "syllabus": {".html": "text/html", ".htm": "text/html"},
    "schedule": {".html": "text/html", ".htm": "text/html"},
    "repository": {".md": "text/markdown", ".pdf": "application/pdf"},
}
_WEB_TYPES = frozenset({"syllabus", "schedule"})
_ARCHIVE_EXTS = frozenset(
    {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".jar"}
)
_DRIVE = re.compile(r"[A-Za-z]:")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_PDF_MAGIC = b"%PDF-"


class UploadRejected(ValueError):
    """The upload as a whole is refused. `code` is stable; the message is
    fixed text and never repeats anything from the upload."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class StoredFile:
    path: str
    content_type: str
    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass(frozen=True)
class ParsedUpload:
    files: tuple[StoredFile, ...]  # sorted by path
    skipped: dict[str, int]
    source_ref: str

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)


def manifest_source_ref(files: Iterable[StoredFile]) -> str:
    """sha256 over the sorted `(file_sha256, path)` manifest lines (§8.1), so
    it doesn't depend on entry order or compression."""
    lines = sorted((f.path, f.sha256) for f in files)
    manifest = "".join(f"{digest}  {path}\n" for path, digest in lines)
    return hashlib.sha256(manifest.encode("utf-8")).hexdigest()


def extension(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _check_path(path: str) -> None:
    """Reject anything that isn't a plain relative path of named components."""
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or _DRIVE.match(path)
        or _CONTROL.search(path)
        or any(part in ("", ".", "..") for part in path.split("/"))
    ):
        raise UploadRejected("unsafe_path", "The upload contains an unsafe path")


def skip_reason(resource_type: str, path: str) -> str | None:
    parts = path.split("/")
    if parts[0] == "__MACOSX" or parts[-1].startswith("._"):
        return "os_metadata"  # macOS AppleDouble files, not content
    ext = extension(path)
    if ext in _ARCHIVE_EXTS:
        return "nested_archive"
    if ext not in _KEPT_TYPES[resource_type]:
        return "unsupported_type"
    if len(path) > FILE_PATH_MAX_CHARS:
        return "path_too_long"
    return None


def _check_type(resource_type: str) -> None:
    if resource_type not in _KEPT_TYPES:
        raise UploadRejected("bad_type", "Unknown resource type")


def _stored(resource_type: str, path: str, data: bytes) -> StoredFile:
    ext = extension(path)
    if ext == ".pdf" and not data.startswith(_PDF_MAGIC):
        raise UploadRejected("not_a_pdf", "A .pdf file is not a PDF")
    return StoredFile(path, _KEPT_TYPES[resource_type][ext], data)


def _finish(
    resource_type: str, files: list[StoredFile], skipped: Counter
) -> ParsedUpload:
    if resource_type in _WEB_TYPES and len(files) != 1:
        raise UploadRejected(
            "html_count", "A web page upload must contain exactly one .html file"
        )
    if not files:
        raise UploadRejected(
            "no_supported_files", "The upload contains no .md or .pdf files"
        )
    files.sort(key=lambda f: f.path)
    return ParsedUpload(tuple(files), dict(skipped), manifest_source_ref(files))


def _check_sizes(size: int, total: int, max_file_bytes: int, max_total_bytes: int):
    if size > max_file_bytes:
        raise UploadRejected("file_too_large", "A file is over the size limit")
    if total > max_total_bytes:
        raise UploadRejected(
            "total_too_large", "The upload is over the total size limit"
        )


def parse_single_file(
    resource_type: str,
    filename: str,
    data: bytes,
    *,
    max_file_bytes: int | None = None,
) -> ParsedUpload:
    """One file: `.html`/`.htm` for web types, `.md`/`.pdf` for repositories.
    Only the file's own name is stored; any client-side folder is dropped."""
    _check_type(resource_type)
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    _check_path(name)
    if extension(name) not in _KEPT_TYPES[resource_type]:
        raise UploadRejected(
            "bad_extension", "The file type doesn't match the resource type"
        )
    limit = max_file_bytes or settings.UPLOAD_MAX_FILE_BYTES
    _check_sizes(len(data), len(data), limit, limit)
    return _finish(resource_type, [_stored(resource_type, name, data)], Counter())


def parse_zip(
    resource_type: str,
    data: bytes,
    *,
    max_entries: int | None = None,
    max_file_bytes: int | None = None,
    max_total_bytes: int | None = None,
) -> ParsedUpload:
    """A zip for any type, read entirely in memory.

    Every entry's path is checked, even ones that would be skipped. A web
    zip must hold exactly one `.html`/`.htm`; a repository zip keeps `.md`
    and `.pdf`. Each kept entry is read up to its declared size + 1 byte:
    zipfile never returns more than the declared size, so an understated
    size fails the CRC check (`bad_entry`) and an overstated one fails the
    length check (`size_mismatch`).
    """
    _check_type(resource_type)
    max_entries = max_entries or settings.UPLOAD_MAX_ENTRIES
    max_file_bytes = max_file_bytes or settings.UPLOAD_MAX_FILE_BYTES
    max_total_bytes = max_total_bytes or settings.UPLOAD_MAX_TOTAL_BYTES
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError, EOFError):
        raise UploadRejected("bad_zip", "The upload is not a readable zip") from None
    if len(infos) > max_entries:
        raise UploadRejected("too_many_entries", "The zip has too many entries")

    names = [i.filename for i in infos]
    for name in names:
        _check_path(name.removesuffix("/"))
    if len(set(names)) != len(names):
        raise UploadRejected("duplicate_path", "The zip contains the same path twice")

    files: list[StoredFile] = []
    skipped: Counter = Counter()
    total = 0
    for info in infos:
        if info.is_dir():
            continue
        if stat.S_ISLNK(info.external_attr >> 16):
            skipped["symlink"] += 1
            continue
        reason = skip_reason(resource_type, info.filename)
        if reason:
            skipped[reason] += 1
            continue
        if info.flag_bits & 0x1:
            raise UploadRejected("encrypted", "Encrypted zip entries are not supported")
        _check_sizes(
            info.file_size, total + info.file_size, max_file_bytes, max_total_bytes
        )
        try:
            with archive.open(info) as entry:
                content = entry.read(info.file_size + 1)
        except (zipfile.BadZipFile, EOFError, NotImplementedError, OSError, ValueError):
            raise UploadRejected("bad_entry", "A zip entry could not be read") from None
        if len(content) != info.file_size:
            raise UploadRejected(
                "size_mismatch", "A zip entry's size doesn't match its header"
            )
        total += len(content)
        files.append(_stored(resource_type, info.filename, content))
    return _finish(resource_type, files, skipped)


def parse_folder(
    resource_type: str,
    entries: Iterable[tuple[str, bytes]],
    *,
    max_entries: int | None = None,
    max_file_bytes: int | None = None,
    max_total_bytes: int | None = None,
) -> ParsedUpload:
    """A folder upload (`webkitdirectory`), repositories only. Paths start at
    the chosen folder's own name and are stored as the browser reported them."""
    _check_type(resource_type)
    if resource_type in _WEB_TYPES:
        raise UploadRejected(
            "folder_not_allowed", "Folder upload is for repositories only"
        )
    max_entries = max_entries or settings.UPLOAD_MAX_ENTRIES
    max_file_bytes = max_file_bytes or settings.UPLOAD_MAX_FILE_BYTES
    max_total_bytes = max_total_bytes or settings.UPLOAD_MAX_TOTAL_BYTES
    entries = list(entries)
    if len(entries) > max_entries:
        raise UploadRejected("too_many_entries", "The folder has too many files")
    for path, _ in entries:
        _check_path(path)
    if len({p for p, _ in entries}) != len(entries):
        raise UploadRejected(
            "duplicate_path", "The folder contains the same path twice"
        )

    files: list[StoredFile] = []
    skipped: Counter = Counter()
    total = 0
    for path, content in entries:
        reason = skip_reason(resource_type, path)
        if reason:
            skipped[reason] += 1
            continue
        total += len(content)
        _check_sizes(len(content), total, max_file_bytes, max_total_bytes)
        files.append(_stored(resource_type, path, content))
    return _finish(resource_type, files, skipped)
