"""Decide what an attachment is from its content. The file name only breaks ties for text formats."""

from __future__ import annotations

import re
from typing import Optional, Tuple

KIND_PDF = "pdf"
KIND_XLSX = "xlsx"
KIND_XLS = "xls"
KIND_CSV = "csv"
KIND_TEXT = "text"
KIND_DOCX = "docx"
KIND_IMAGE = "image"
KIND_STEP = "step"
KIND_IGES = "iges"
KIND_DXF = "dxf"
KIND_DWG = "dwg"
KIND_UNKNOWN = "unknown"

KINDS = (
    KIND_PDF, KIND_XLSX, KIND_XLS, KIND_CSV, KIND_TEXT, KIND_DOCX, KIND_IMAGE,
    KIND_STEP, KIND_IGES, KIND_DXF, KIND_DWG, KIND_UNKNOWN,
)
CAD_KINDS = (KIND_STEP, KIND_IGES, KIND_DXF, KIND_DWG)

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
DXF_BINARY_MAGIC = b"AutoCAD Binary DXF"

_IMAGE_MAGICS: Tuple[Tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"II*\x00", "tiff"),
    (b"MM\x00*", "tiff"),
)
_TEXT_EXTENSIONS = {"csv": KIND_CSV, "tsv": KIND_CSV, "txt": KIND_TEXT}


def extension(filename: str) -> str:
    stem, dot, ext = filename.rpartition(".")
    return ext.strip().lower() if dot and stem else ""


def image_format(data: bytes) -> Optional[str]:
    for magic, name in _IMAGE_MAGICS:
        if data.startswith(magic):
            return name
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    # "BM" alone is too short to be a signature: check the declared size and header length too.
    if data[:2] == b"BM" and len(data) > 30 and int.from_bytes(data[14:18], "little") in (12, 40, 52, 56, 108, 124):
        return "bmp"
    return None


def _looks_like_iges(data: bytes) -> bool:
    for line in data[:400].splitlines()[:2]:
        if len(line) >= 80 and line[72:73] in (b"S", b"G") and line[73:80].strip().isdigit():
            return True
    return False


def _looks_like_dxf(data: bytes) -> bool:
    tokens = [t.strip() for t in data[:4000].lstrip(b"\xef\xbb\xbf").splitlines()]
    i = 0
    while i + 1 < len(tokens) and tokens[i] == b"999":  # comments
        i += 2
    return i + 1 < len(tokens) and tokens[i] == b"0" and tokens[i + 1].upper() == b"SECTION"


def _ole_contains(data: bytes, stream: str) -> bool:
    """OLE directory entries hold stream names in UTF-16LE."""
    return stream.encode("utf-16-le") in data


def detect_kind(data: bytes, filename: str) -> Tuple[str, Optional[str]]:
    """Return ``(kind, detail)``. ``detail`` explains an unknown kind or names an image format."""
    ext = extension(filename)
    if b"%PDF-" in data[:1024]:
        return KIND_PDF, None
    fmt = image_format(data)
    if fmt:
        return KIND_IMAGE, fmt
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        # Member names are stored uncompressed, so this needs no unpacking.
        is_word = b"word/document" in data
        is_excel = b"xl/workbook" in data
        if is_word != is_excel:
            return (KIND_DOCX if is_word else KIND_XLSX), None
        if ext in ("docx", "docm", "dotx", "dotm"):
            return KIND_DOCX, None
        if ext in ("xlsx", "xlsm", "xltx", "xltm"):
            return KIND_XLSX, None
        return KIND_UNKNOWN, "archive"
    if data.startswith(OLE_MAGIC):
        if _ole_contains(data, "EncryptedPackage"):
            return KIND_UNKNOWN, "encrypted"
        if _ole_contains(data, "WordDocument"):
            return KIND_UNKNOWN, "legacy_word"
        if ext == "xls" or _ole_contains(data, "Workbook") or _ole_contains(data, "Book"):
            return KIND_XLS, None
        return KIND_UNKNOWN, "ole"
    if data.startswith(DXF_BINARY_MAGIC):
        return KIND_DXF, "binary"
    if re.match(rb"AC1[0-9]{3}", data[:6]) or re.match(rb"(?:MC0\.0|AC1\.\d|AC2\.\d|AC\d\.\d\d)", data[:6]):
        return KIND_DWG, None
    if b"ISO-10303-21" in data[:1024]:
        return KIND_STEP, None
    if _looks_like_iges(data):
        return KIND_IGES, None
    if _looks_like_dxf(data):
        return KIND_DXF, None
    if ext in _TEXT_EXTENSIONS and looks_like_text(data):
        return _TEXT_EXTENSIONS[ext], None
    if ext == "xls" and looks_like_text(data) and b"<" not in data[:200]:
        # Some systems export tab-separated text under an .xls name.
        return KIND_CSV, None
    return KIND_UNKNOWN, None


def looks_like_text(data: bytes) -> bool:
    sample = data[:8192]
    if sample[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return True
    if b"\x00" in sample:
        return False
    control = sum(1 for b in sample if b < 32 and b not in (9, 10, 12, 13))
    return control <= len(sample) // 200
