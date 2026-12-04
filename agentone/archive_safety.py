"""Bounded ZIP/DOCX reading helpers.

The limits are enforced before and during decompression; a central-directory
size is not trusted.  Callers never use ``ZipFile.read`` on untrusted input.
"""
import io
import posixpath
import zipfile

MAX_SKILL_FILES = 50
MAX_SKILL_BYTES = 5 * 1024 * 1024
MAX_SKILL_META_BYTES = 256 * 1024
MAX_ZIP_RATIO = 100
MAX_DOCX_ENTRIES = 256
MAX_DOCX_BYTES = 20 * 1024 * 1024


class ArchiveError(ValueError):
    pass


def safe_path(name):
    path = str(name or "").strip()
    if (not path or "\x00" in path or "\\" in path or path.startswith("/")
            or ".." in path.split("/")):
        raise ArchiveError("invalid archive path")
    normalized = posixpath.normpath(path)
    if normalized in ("", ".") or normalized.startswith("../"):
        raise ArchiveError("invalid archive path")
    return normalized


def open_zip(raw, *, max_entries, max_bytes, max_ratio=MAX_ZIP_RATIO):
    raw = raw or b""
    if len(raw) > max_bytes:
        raise ArchiveError("archive exceeds compressed size limit")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveError("invalid ZIP package") from exc
    infos = archive.infolist()
    if len(infos) > max_entries:
        raise ArchiveError("archive has too many entries")
    total = 0
    seen = set()
    for info in infos:
        name = info.filename
        if info.is_dir():
            continue
        path = safe_path(name)
        if path in seen:
            raise ArchiveError("duplicate archive path")
        seen.add(path)
        if info.flag_bits & 0x1:
            raise ArchiveError("encrypted archive entries are not supported")
        if info.file_size < 0 or info.compress_size < 0:
            raise ArchiveError("invalid archive entry size")
        total += info.file_size
        if total > max_bytes:
            raise ArchiveError("archive expands beyond the size limit")
        if info.file_size > 1024 and info.compress_size:
            if info.file_size / info.compress_size > max_ratio:
                raise ArchiveError("archive compression ratio is too high")
    return archive


def read_entry(archive, name, limit):
    """Read at most ``limit`` actual bytes, rejecting a larger entry."""
    if limit <= 0:
        raise ArchiveError("archive entry exceeds the size limit")
    try:
        with archive.open(name) as handle:
            data = handle.read(limit + 1)
    except (KeyError, RuntimeError, OSError, zipfile.BadZipFile) as exc:
        raise ArchiveError("archive entry cannot be read") from exc
    if len(data) > limit:
        raise ArchiveError("archive entry exceeds the size limit")
    return data
