"""CSV, TSV, and plain text readers."""

from __future__ import annotations

import csv
import io
import re
from typing import List, Tuple

from .limits import AttachmentLimits
from .model import Deadline, Document, Table
from .safety import ExtractionStop

_MAX_CELL_CHARS = 4_000
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def decode_text(data: bytes) -> Tuple[str, str]:
    """Return ``(text, encoding)``. Order: byte order mark, UTF-8, GB18030, Windows-1252."""
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        candidates = ["utf-32"]
    elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
        candidates = ["utf-16"]
    else:
        candidates = ["utf-8-sig", "gb18030"]
    for encoding in candidates:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if encoding == "gb18030" and not _plausible_chinese(text):
            break
        return text, encoding.removesuffix("-sig")
    return data.decode("cp1252", errors="replace"), "cp1252"


def _plausible_chinese(text: str) -> bool:
    """Western European bytes can decode as GB18030, but give lone CJK characters inside Latin words."""
    runs = _CJK_RUN_RE.findall(text[:20_000])
    return sum(1 for r in runs if len(r) >= 2) * 2 >= len(runs)


def _delimiter(text: str) -> str:
    """Pick the delimiter that splits the most of the first lines; comma if none does."""
    lines = [line for line in text.splitlines()[:20] if line.strip()]
    best, best_score = ",", 0
    for delimiter in (",", ";", "\t", "|"):
        score = sum(1 for line in lines if line.count(delimiter) >= 1) * 100 + sum(
            min(line.count(delimiter), 50) for line in lines
        )
        if any(delimiter in line for line in lines) and score > best_score:
            best, best_score = delimiter, score
    return best


def read_csv(data: bytes, limits: AttachmentLimits, _deadline: Deadline) -> Document:
    text, encoding = decode_text(data)
    doc = Document(metadata={"encoding": encoding})
    rows: List[Tuple[int, List[str]]] = []
    previous = csv.field_size_limit(max(_MAX_CELL_CHARS, limits.max_text_chars))
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=_delimiter(text))
        for number, cells in enumerate(reader, start=1):
            if len(rows) >= limits.max_rows:
                doc.warn("rows_truncated", partial=True)
                break
            if len(cells) > limits.max_columns:
                doc.warn("columns_truncated", partial=True)
            values = [c[:_MAX_CELL_CHARS].strip() for c in cells[: limits.max_columns]]
            if any(values):
                rows.append((number, values))
    except csv.Error:
        raise ExtractionStop("failed", "corrupt_document") from None
    finally:
        csv.field_size_limit(previous)
    doc.metadata["rows_read"] = len(rows)
    if rows:
        doc.tables.append(Table("csv", rows))
    else:
        doc.status, doc.error_code = "no_text", "no_text_found"
    return doc


def read_text(data: bytes, limits: AttachmentLimits, _deadline: Deadline) -> Document:
    text, encoding = decode_text(data)
    doc = Document(metadata={"encoding": encoding})
    if len(text) > limits.max_text_chars:
        text = text[: limits.max_text_chars]
        doc.warn("text_truncated", partial=True)
    doc.lines = [(f"line {n}", line) for n, line in enumerate(text.splitlines(), start=1) if line.strip()]
    doc.metadata["lines_read"] = len(doc.lines)
    if not doc.lines:
        doc.status, doc.error_code = "no_text", "no_text_found"
    return doc
