"""PDF text layer, through the optional pypdf package, plus OCR for pages without text.

JavaScript, launch actions, and embedded files in a PDF are never run or opened.
"""

from __future__ import annotations

import io
import re
from typing import List, Optional, Tuple

from . import ocr
from .fields import has_parts_list, is_header_row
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


_Cell = Tuple[int, int, str]  # start, end, text


def _layout_rows(layout: str) -> List[Tuple[int, List[str]]]:
    """Split fixed-width lines into cells. Below a header, every cell goes under the header it lines up with."""
    columns: List[_Cell] = []
    rows: List[Tuple[int, List[str]]] = []
    for number, line in enumerate(layout.splitlines(), start=1):
        cells = _cells_with_offsets(line.rstrip())
        if not cells:
            continue
        if is_header_row([text for _start, _end, text in cells]):
            columns = cells
        if not columns or len(cells) > len(columns):
            rows.append((number, [text for _start, _end, text in cells]))
            continue
        row = [""] * len(columns)
        for index, (_start, _end, text) in zip(_align(cells, columns), cells):
            row[index] = text
        rows.append((number, row))
    return rows


def _cells_with_offsets(line: str) -> List[_Cell]:
    cells = []
    position = 0
    for gap in list(_COLUMN_GAP_RE.finditer(line)) + [None]:
        end = gap.start() if gap else len(line)
        if line[position:end].strip():
            cells.append((position, end, line[position:end].strip()))
        position = gap.end() if gap else end
    return cells


def _align(cells: List[_Cell], columns: List[_Cell]) -> List[int]:
    """A column for each cell, from left to right, with the smallest total distance.

    Left-, center-, and right-aligned columns all work: cells that overlap their header have
    distance 0, whichever edge they share with it.
    """
    far = float("inf")
    best: List[List[Tuple[float, List[int]]]] = [[(0.0, [])] * (len(columns) + 1)]
    for count, cell in enumerate(cells, start=1):
        row: List[Tuple[float, List[int]]] = [(far, [])] * (len(columns) + 1)
        for c, column in enumerate(columns, start=1):
            skipped, used = row[c - 1], best[count - 1][c - 1]
            cost = used[0] + _distance(cell, column)
            row[c] = (cost, used[1] + [c - 1]) if cost < skipped[0] else skipped
        best.append(row)
    return best[-1][-1][1]


def _distance(cell: _Cell, column: _Cell) -> float:
    gap = max(cell[0] - column[1], column[0] - cell[1], 0)
    edges = min(abs(cell[0] - column[0]), abs(cell[1] - column[1]), abs(cell[0] + cell[1] - column[0] - column[1]) / 2)
    return gap * 10 + edges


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
