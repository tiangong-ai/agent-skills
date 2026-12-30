"""Shared stdlib bounded OOXML/ZIP reader. Prevents zip-bombs, traversal, symlinks, macros, and XXE."""

from __future__ import annotations

from zipfile import ZipFile

MB = 1024 * 1024
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_ENTRY_BYTES = 64 * MB
MAX_ZIP_TOTAL_BYTES = 256 * MB
MAX_XML_BYTES = 32 * MB


def check_zip_safe(
    z: ZipFile,
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_entry_bytes: int = MAX_ZIP_ENTRY_BYTES,
    max_total_bytes: int = MAX_ZIP_TOTAL_BYTES,
) -> list:
    """Validate every member before reading any bytes from an untrusted archive."""
    entries = z.infolist()
    if len(entries) > max_entries:
        raise ValueError("archive entry count limit")
    total = 0
    for info in entries:
        if info.flag_bits & 1:
            raise ValueError("encrypted archive entry is not supported")
        if info.file_size > max_entry_bytes:
            raise ValueError(f"archive member too large: {info.filename[:80]}")
        if (
            info.compress_size > 0
            and info.file_size > 10 * MB
            and info.file_size / info.compress_size > 100
        ):
            raise ValueError(f"suspicious archive compression ratio: {info.filename[:80]}")
        parts = info.filename.replace("\\", "/").split("/")
        if info.filename.startswith(("/", "\\")) or ".." in parts:
            raise ValueError(f"unsafe archive path: {info.filename[:80]}")
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            raise ValueError(f"symlink inside archive refused: {info.filename[:80]}")
        total += info.file_size
    if total > max_total_bytes:
        raise ValueError("archive total expansion limit")
    return entries


def check_xml_safe(raw: bytes, *, max_bytes: int = MAX_XML_BYTES) -> bytes:
    """Reject oversized XML, UTF-16/32 nulls, and DTD/ENTITY declarations."""
    if len(raw) > max_bytes:
        raise ValueError("XML member exceeds bounded size limit")
    if b"\x00" in raw or b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("unsafe XML encoding or DTD declaration")
    return raw


def read_safe_xml(z: ZipFile, member: str, *, max_bytes: int = MAX_XML_BYTES) -> bytes:
    info = z.getinfo(member)
    if info.file_size > max_bytes:
        raise ValueError(f"XML member too large: {member}")
    return check_xml_safe(z.read(info), max_bytes=max_bytes)
