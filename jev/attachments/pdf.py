"""PDF text layer, through the optional pypdf package, plus OCR for pages without text.

JavaScript, launch actions, and embedded files in a PDF are never run or opened.
"""

from __future__ import annotations

import io
import re
from typing import List, Optional, Tuple

from . import ocr
from .fields import has_parts_list
from .limits import AttachmentLimits
from .model import Deadline, Document, Table
from .safety import ExtractionStop

# A page with fewer visible characters than this (for example only a page number) counts as a scan.
_MIN_PAGE_TEXT = 20
_COLUMN_GAP_RE = re.compile(r" {2,}|\t+")


def read_pdf(
    data: bytes, limits: AttachmentLimits, deadline: Deadline, ocr_options: Optional[ocr.OcrOptions] = None
) -> Document:
    try:
        import pypdf  # type: ignore[import-not-found]
    except ImportError:
        raise ExtractionStop("dependency_missing", "pdf_reader_not_installed") from None
    limit_error = getattr(pypdf.errors, "LimitReachedError", MemoryError)

    doc = Document()
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractionStop("encrypted", "encrypted_document")
        pages = len(reader.pages)
    except (ExtractionStop, MemoryError):
        raise
    except pypdf.errors.DependencyError:
        # AES-encrypted file without the cryptography package.
        raise ExtractionStop("encrypted", "encrypted_document") from None
    except limit_error:
        raise ExtractionStop("rejected", "content_too_large") from None
    except Exception:
        raise ExtractionStop("failed", "corrupt_document") from None

    chars = 0
    scanned: List[int] = []
    pages_read = 0
    for index in range(min(pages, limits.max_pdf_pages)):
        if deadline.passed():
            doc.warn("time_limit_reached", partial=True)
            break
        try:
            page = reader.pages[index]
            text = page.extract_text() or ""
            rows = _layout_rows(_layout_text(page)) if _may_have_table(text) else []
        except MemoryError:
            raise
        except limit_error:
            doc.warn("oversized_pages", partial=True)  # a decompression bomb, or an extreme drawing
            continue
        except Exception:
            doc.warn("unreadable_pages", partial=True)
            continue
        pages_read += 1
        if len(re.sub(r"\s", "", text)) < _MIN_PAGE_TEXT:
            scanned.append(index)
        if chars + len(text) > limits.max_text_chars:
            text = text[: limits.max_text_chars - chars]
            rows = []
            doc.warn("text_truncated", partial=True)
        chars += len(text)
        location = f"page {index + 1}"
        if has_parts_list(rows):
            doc.tables.append(Table(location, rows))  # the same text, with its columns
        else:
            doc.lines.extend((location, line) for line in text.splitlines() if line.strip())
        if chars >= limits.max_text_chars:
            break

    if pages > limits.max_pdf_pages:
        doc.warn("pages_truncated", partial=True)
    doc.metadata.update(pages=pages, pages_read=pages_read, pages_without_text=len(scanned))
    if not pages_read:
        if "time_limit_reached" in doc.warnings:
            raise ExtractionStop("timeout", "time_limit")
        if "oversized_pages" in doc.warnings:
            raise ExtractionStop("rejected", "content_too_large")
        raise ExtractionStop("failed", "corrupt_document")
    if scanned and ocr_options is not None:
        _ocr_pages(data, doc, scanned, limits, deadline, ocr_options)
    if doc.ocr_used:
        if not doc.lines and not doc.tables:
            doc.status, doc.error_code = "no_text", "no_text_found"
    elif len(scanned) == pages_read:
        doc.status, doc.error_code = "no_text", "no_text_layer"
    elif scanned:
        doc.warn("pages_without_text", partial=True)
    return doc


def _may_have_table(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in ("qty", "quantity", "q'ty", "数量")) and any(
        k in low for k in ("part", "item", "description", "material", "drawing", "名称", "品名", "图号", "材", "规格")
    )


def _layout_text(page: object) -> str:
    """Text with column positions kept. Used only to read tables, so a failure is not fatal."""
    try:
        return page.extract_text(extraction_mode="layout", layout_mode_space_vertically=False) or ""  # type: ignore[attr-defined]
    except MemoryError:
        raise
    except Exception:
        return ""


def _layout_rows(layout: str) -> List[Tuple[int, List[str]]]:
    """Split fixed-width lines into cells placed under the column they start closest to."""
    lines = [line.rstrip() for line in layout.splitlines()]
    split = [_cells_with_offsets(line) for line in lines]
    columns: List[int] = []
    rows: List[Tuple[int, List[str]]] = []
    for number, cells in enumerate(split, start=1):
        if not cells:
            continue
        if len(cells) > len(columns) or (len(cells) >= 2 and not _fits(cells, columns)):
            columns = [offset for offset, _text in cells]
        row = [""] * len(columns)
        for offset, text in cells:
            nearest = min(range(len(columns)), key=lambda i: abs(columns[i] - offset))
            row[nearest] = f"{row[nearest]} {text}".strip()
        rows.append((number, row))
    return rows


def _cells_with_offsets(line: str) -> List[Tuple[int, str]]:
    cells = []
    position = 0
    for gap in list(_COLUMN_GAP_RE.finditer(line)) + [None]:
        end = gap.start() if gap else len(line)
        if line[position:end].strip():
            cells.append((position, line[position:end].strip()))
        position = gap.end() if gap else end
    return cells


def _fits(cells: List[Tuple[int, str]], columns: List[int]) -> bool:
    """True if every cell starts near a different known column."""
    used = set()
    for offset, _text in cells:
        nearest = min(range(len(columns)), key=lambda i: abs(columns[i] - offset))
        if nearest in used:
            return False
        used.add(nearest)
    return True


def _ocr_pages(
    data: bytes, doc: Document, scanned: List[int], limits: AttachmentLimits,
    deadline: Deadline, options: ocr.OcrOptions,
) -> None:
    if not options.can_render_pdf:
        doc.warn("ocr_unavailable")
        return
    if len(scanned) > limits.max_ocr_pages:
        doc.warn("ocr_page_limit", partial=True)
    for index in scanned[: limits.max_ocr_pages]:
        if deadline.passed():
            doc.warn("time_limit_reached", partial=True)
            break
        text = ocr.read_pdf_page(data, index + 1, deadline, options)
        if text is None:
            doc.warn("ocr_failed", partial=True)
            continue
        doc.ocr_used = True
        doc.lines.extend((f"page {index + 1} (OCR)", line) for line in text.splitlines() if line.strip())
