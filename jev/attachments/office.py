"""XLSX, XLS, and DOCX readers.

Only cell and paragraph text is read. Formulas are never evaluated (the cached value stored in
the file is used), macros are never loaded or run, and external links are never followed.
"""

from __future__ import annotations

import io
import posixpath
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from .limits import AttachmentLimits
from .model import Deadline, Document, Table
from .safety import ExtractionStop, Name, SafeZip, parse_xml

_MAX_CELL_CHARS = 4_000


def _relationships(archive: SafeZip, rels_name: str, base_dir: str) -> Dict[str, Tuple[str, str]]:
    """Map relationship id to (type, member name). External targets are dropped."""
    found: Dict[str, Tuple[str, str]] = {}
    if rels_name not in archive:
        return found

    def start(name: Name, attrs: Dict[str, str]) -> None:
        if name[1] != "Relationship" or attrs.get("TargetMode") == "External":
            return
        target = attrs.get("Target", "").replace("\\", "/")
        joined = target.lstrip("/") if target.startswith("/") else posixpath.join(base_dir, target)
        member = posixpath.normpath(joined)
        if member in archive:  # a target above the archive root ("../") matches no member
            found[attrs.get("Id", "")] = (attrs.get("Type", ""), member)

    parse_xml(archive.read(rels_name), start=start)
    return found


def _main_part(archive: SafeZip, default: str) -> str:
    for rel_type, member in _relationships(archive, "_rels/.rels", "").values():
        if rel_type.endswith("/officeDocument") and member in archive:
            return member
    if default in archive:
        return default
    raise ExtractionStop("failed", "corrupt_document")


def _note_macros(archive: SafeZip, doc: Document) -> None:
    has_macros = any(n.lower().endswith("vbaproject.bin") for n in archive.names())
    doc.metadata["has_macros"] = has_macros
    if has_macros:
        doc.warn("macros_ignored")


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------

_BUILTIN_DATE_FORMATS = frozenset(list(range(14, 18)) + [22] + list(range(27, 37)) + list(range(50, 59)))
_COLUMN_RE = re.compile(r"^([A-Z]{1,3})\d+$")


def _is_date_format(code: str) -> bool:
    """True if a custom number format shows a calendar date (not only a time)."""
    code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]', "", code).lower()
    return "y" in code or ("d" in code and "m" in code)


def _column_index(ref: str) -> Optional[int]:
    m = _COLUMN_RE.match(ref)
    if not m:
        return None
    index = 0
    for ch in m.group(1):
        index = index * 26 + ord(ch) - 64
    return index - 1


def format_number(value: float) -> str:
    if value == int(value) and abs(value) < 1e15:
        return str(int(value))
    return format(value, ".10g")


def excel_date(serial: float, date1904: bool) -> Optional[str]:
    """Excel serial number to ISO date. Serial 60 is Excel's non-existent 1900-02-29."""
    if not 1 <= serial < 2_958_466:
        return None
    if date1904:
        day = date(1904, 1, 1) + timedelta(days=int(serial))
    else:
        day = date(1899, 12, 30 if serial >= 60 else 31) + timedelta(days=int(serial))
    return day.isoformat()


def _shared_strings(archive: SafeZip, member: str) -> List[str]:
    strings: List[str] = []
    parts: List[str] = []
    state = {"text": False, "phonetic": 0, "chars": 0}

    def start(name: Name, _attrs: Dict[str, str]) -> None:
        if name[1] == "si":
            parts.clear()
            state["chars"] = 0
        elif name[1] == "rPh":
            state["phonetic"] += 1
        elif name[1] == "t":
            state["text"] = state["phonetic"] == 0

    def end(name: Name) -> None:
        if name[1] == "t":
            state["text"] = False
        elif name[1] == "rPh":
            state["phonetic"] -= 1
        elif name[1] == "si":
            strings.append("".join(parts))

    def text(chunk: str) -> None:
        if state["text"] and state["chars"] < _MAX_CELL_CHARS:
            parts.append(chunk[: _MAX_CELL_CHARS - state["chars"]])
            state["chars"] += len(chunk)

    parse_xml(archive.read(member), start=start, end=end, text=text)
    return strings


def _date_styles(archive: SafeZip, member: str) -> Set[int]:
    custom: Dict[int, str] = {}
    styles: Set[int] = set()
    state = {"in_xfs": False, "index": 0}

    def start(name: Name, attrs: Dict[str, str]) -> None:
        if name[1] == "numFmt":
            try:
                custom[int(attrs.get("numFmtId", ""))] = attrs.get("formatCode", "")[:200]
            except ValueError:
                pass
        elif name[1] == "cellXfs":
            state["in_xfs"] = True
        elif name[1] == "xf" and state["in_xfs"]:
            try:
                fmt = int(attrs.get("numFmtId", "0"))
            except ValueError:
                fmt = 0
            if fmt in _BUILTIN_DATE_FORMATS or (fmt in custom and _is_date_format(custom[fmt])):
                styles.add(state["index"])
            state["index"] += 1

    def end(name: Name) -> None:
        if name[1] == "cellXfs":
            state["in_xfs"] = False

    parse_xml(archive.read(member), start=start, end=end)
    return styles


class _SheetFull(Exception):
    """Row limit reached; the rows read so far are kept."""


def _zero_size(raw: Optional[str]) -> bool:
    """A row of height 0, or a column of width 0, is hidden even without hidden="1"."""
    try:
        return raw is not None and float(raw) == 0
    except ValueError:
        return False


_MERGE_RE = re.compile(r"^([A-Z]{1,3}\d+):([A-Z]{1,3}\d+)$")
_MAX_MERGES = 5_000


def _fill_down(rows: List[List[str]], text: str, column: int) -> None:
    """Repeat the text of a cell that is merged over several rows, as a reader of the table sees it.

    Numbers are not repeated: a merged quantity may be the total of its rows.
    """
    if re.fullmatch(r"[\d\s.,]*", text):
        return
    for cells in rows:
        cells.extend([""] * (column + 1 - len(cells)))
        if not cells[column]:
            cells[column] = text


class _SheetReader:
    def __init__(self, strings: List[str], date_styles: Set[int], date1904: bool,
                 limits: AttachmentLimits, row_budget: int) -> None:
        self.rows: List[Tuple[int, List[str]]] = []
        self.cut_columns = False
        self.skipped_hidden = False
        self._hidden_columns: List[Tuple[int, int]] = []
        self._row_hidden = False
        self._merges: List[Tuple[int, int, int]] = []  # (column, first row, last row)
        self._strings = strings
        self._dates = date_styles
        self._date1904 = date1904
        self._limits = limits
        self._row_budget = row_budget
        self._row_no = 0
        self._cells: Dict[int, str] = {}
        self._next_col = 0
        self._col: Optional[int] = None
        self._type = "n"
        self._style = -1
        self._value: List[str] = []
        self._capture = False
        self._in_cell = False
        self._phonetic = 0

    def start(self, name: Name, attrs: Dict[str, str]) -> None:
        tag = name[1]
        if tag == "row":
            try:
                self._row_no = int(attrs.get("r", ""))
            except ValueError:
                self._row_no += 1
            self._cells = {}
            self._next_col = 0
            self._row_hidden = attrs.get("hidden", "0").lower() in ("1", "true") or _zero_size(attrs.get("ht"))
        elif tag == "col" and (
            attrs.get("hidden", "0").lower() in ("1", "true") or _zero_size(attrs.get("width"))
        ):
            try:
                self._hidden_columns.append((int(attrs.get("min", "")) - 1, int(attrs.get("max", "")) - 1))
            except ValueError:
                pass
        elif tag == "mergeCell" and len(self._merges) < _MAX_MERGES:
            m = _MERGE_RE.match(attrs.get("ref", ""))
            if m:
                first, last = (int(re.sub(r"\D", "", ref)) for ref in m.groups())
                column = _column_index(m.group(1))
                if last > first and column is not None and column < self._limits.max_columns:
                    self._merges.append((column, first, last))
        elif tag == "c":
            col = _column_index(attrs.get("r", ""))
            self._col = self._next_col if col is None else col
            self._next_col = self._col + 1
            self._type = attrs.get("t", "n")
            try:
                self._style = int(attrs.get("s", "-1"))
            except ValueError:
                self._style = -1
            self._value = []
            self._in_cell = True
        elif tag == "rPh":
            self._phonetic += 1
        elif tag in ("v", "t") and self._in_cell:
            self._capture = self._phonetic == 0

    def end(self, name: Name) -> None:
        tag = name[1]
        if tag in ("v", "t"):
            self._capture = False
        elif tag == "rPh":
            self._phonetic -= 1
        elif tag == "c":
            self._in_cell = False
            text = self._cell_text("".join(self._value))
            if text and self._col is not None:
                if self._row_hidden or any(a <= self._col <= b for a, b in self._hidden_columns):
                    self.skipped_hidden = True
                elif self._col < self._limits.max_columns:
                    self._cells[self._col] = text
                else:
                    self.cut_columns = True
        elif tag == "row" and self._cells:
            if len(self.rows) >= self._row_budget:
                raise _SheetFull
            width = max(self._cells) + 1
            self.rows.append((self._row_no, [self._cells.get(i, "") for i in range(width)]))

    def fill_merged_cells(self) -> None:
        for column, first, last in self._merges:
            covered = [cells for number, cells in self.rows if first <= number <= last] if self.rows else []
            if len(covered) > 1 and column < len(covered[0]):
                _fill_down(covered[1:], covered[0][column], column)

    def text(self, chunk: str) -> None:
        if self._capture and len(self._value) < 64:
            self._value.append(chunk[:_MAX_CELL_CHARS])

    def _cell_text(self, raw: str) -> str:
        raw = raw[:_MAX_CELL_CHARS]
        if self._type == "s":
            try:
                index = int(raw)
            except ValueError:
                return ""
            return self._strings[index].strip() if 0 <= index < len(self._strings) else ""
        if self._type in ("str", "inlineStr", "d"):
            return raw.strip()
        if self._type == "b":
            return "TRUE" if raw.strip() == "1" else "FALSE"
        if self._type == "e" or not raw.strip():
            return ""
        try:
            number = float(raw)
        except ValueError:
            return raw.strip()
        if number != number or number in (float("inf"), float("-inf")):
            return ""
        if self._style in self._dates:
            return excel_date(number, self._date1904) or format_number(number)
        return format_number(number)


def read_xlsx(data: bytes, limits: AttachmentLimits, deadline: Deadline) -> Document:
    archive = SafeZip(data, limits)
    doc = Document()
    _note_macros(archive, doc)
    workbook = _main_part(archive, "xl/workbook.xml")
    base = posixpath.dirname(workbook)
    rels = _relationships(archive, posixpath.join(base, "_rels", posixpath.basename(workbook) + ".rels"), base)
    sheets: List[Tuple[str, str]] = []  # (title, member)
    flags = {"date1904": False, "hidden": False}

    def start(name: Name, attrs: Dict[str, str]) -> None:
        if name[1] == "workbookPr":
            flags["date1904"] = attrs.get("date1904", "0").lower() in ("1", "true")
        elif name[1] == "sheet":
            member = rels.get(attrs.get("id", ""), ("", ""))[1]
            if attrs.get("state", "visible") != "visible":
                flags["hidden"] = True  # a person opening the file would not see it
            elif member in archive:
                sheets.append((attrs.get("name", "")[:80], member))

    parse_xml(archive.read(workbook), start=start)
    if not sheets:
        raise ExtractionStop("failed", "corrupt_document")

    strings: List[str] = []
    date_styles: Set[int] = set()
    for rel_type, member in rels.values():
        if member not in archive:
            continue
        if rel_type.endswith("/sharedStrings"):
            strings = _shared_strings(archive, member)
        elif rel_type.endswith("/styles"):
            date_styles = _date_styles(archive, member)

    rows_read = 0
    sheets_read = 0
    for title, member in sheets:
        if sheets_read >= limits.max_sheets:
            doc.warn("sheets_truncated", partial=True)
            break
        if deadline.passed():
            doc.warn("time_limit_reached", partial=True)
            break
        reader = _SheetReader(strings, date_styles, flags["date1904"], limits, limits.max_rows - rows_read)
        try:
            parse_xml(archive.read(member), start=reader.start, end=reader.end, text=reader.text)
        except _SheetFull:
            doc.warn("rows_truncated", partial=True)
        reader.fill_merged_cells()
        if reader.skipped_hidden:
            doc.warn("hidden_cells_ignored")
        if reader.cut_columns:
            doc.warn("columns_truncated", partial=True)
        sheets_read += 1
        rows_read += len(reader.rows)
        if reader.rows:
            doc.tables.append(Table(f"sheet {title}", reader.rows))
        if rows_read >= limits.max_rows:
            if sheets_read < len(sheets):
                doc.warn("rows_truncated", partial=True)
            break
    if flags["hidden"]:
        doc.warn("hidden_sheets_ignored")
    doc.metadata.update(sheets=len(sheets), sheets_read=sheets_read, rows_read=rows_read)
    if not rows_read:
        doc.status, doc.error_code = "no_text", "no_text_found"
    return doc


# ---------------------------------------------------------------------------
# XLS (BIFF), through the optional xlrd package
# ---------------------------------------------------------------------------


class _NullLog:
    def write(self, *_args: Any) -> None:
        return

    def flush(self) -> None:
        return


def read_xls(data: bytes, limits: AttachmentLimits, deadline: Deadline) -> Document:
    try:
        import xlrd  # type: ignore[import-not-found]
    except ImportError:
        raise ExtractionStop("dependency_missing", "xls_reader_not_installed") from None
    doc = Document()
    doc.metadata["has_macros"] = "_VBA_PROJECT".encode("utf-16-le") in data
    if doc.metadata["has_macros"]:
        doc.warn("macros_ignored")
    try:
        book = xlrd.open_workbook(file_contents=data, on_demand=True, ragged_rows=True, logfile=_NullLog())
    except xlrd.XLRDError as exc:
        if "encrypted" in str(exc).lower():
            raise ExtractionStop("encrypted", "encrypted_document") from None
        raise ExtractionStop("failed", "corrupt_document") from None
    except MemoryError:
        raise
    except Exception:
        # xlrd raises many exception types on damaged files (struct.error, AssertionError, ...).
        raise ExtractionStop("failed", "corrupt_document") from None

    rows_read = 0
    sheets_read = 0
    for index in range(book.nsheets):
        if sheets_read >= limits.max_sheets:
            doc.warn("sheets_truncated", partial=True)
            break
        if deadline.passed():
            doc.warn("time_limit_reached", partial=True)
            break
        try:
            sheet = book.sheet_by_index(index)
        except MemoryError:
            raise
        except Exception:
            doc.warn("unreadable_sheets", partial=True)
            continue
        if getattr(sheet, "visibility", 0):
            doc.warn("hidden_sheets_ignored")
            book.unload_sheet(index)
            continue
        rows: List[Tuple[int, List[str]]] = []
        for r in range(sheet.nrows):
            if rows_read + len(rows) >= limits.max_rows:
                doc.warn("rows_truncated", partial=True)
                break
            cells = sheet.row(r)
            if len(cells) > limits.max_columns:
                doc.warn("columns_truncated", partial=True)
            texts = [_xls_cell_text(xlrd, c, book.datemode) for c in cells[: limits.max_columns]]
            while texts and not texts[-1]:
                texts.pop()
            if texts:
                rows.append((r + 1, texts))
        sheets_read += 1
        rows_read += len(rows)
        if rows:
            doc.tables.append(Table(f"sheet {sheet.name[:80]}", rows))
        book.unload_sheet(index)
    doc.metadata.update(sheets=book.nsheets, sheets_read=sheets_read, rows_read=rows_read)
    if not rows_read:
        doc.status, doc.error_code = "no_text", "no_text_found"
    return doc


def _xls_cell_text(xlrd: Any, cell: Any, datemode: int) -> str:
    if cell.ctype == xlrd.XL_CELL_TEXT:
        return str(cell.value)[:_MAX_CELL_CHARS].strip()
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        return format_number(cell.value)
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            value: datetime = xlrd.xldate_as_datetime(cell.value, datemode)
            return value.date().isoformat()
        except (ValueError, OverflowError):
            return format_number(cell.value)
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if cell.value else "FALSE"
    return ""


# ---------------------------------------------------------------------------
# DOCX
# ---------------------------------------------------------------------------


def read_docx(data: bytes, limits: AttachmentLimits, _deadline: Deadline) -> Document:
    archive = SafeZip(data, limits)
    doc = Document()
    _note_macros(archive, doc)
    member = _main_part(archive, "word/document.xml")
    body = _DocxBody(limits.max_text_chars)
    parse_xml(archive.read(member), start=body.start, end=body.end, text=body.text)
    doc.lines = body.lines
    doc.tables = body.tables
    doc.metadata.update(paragraphs=len(body.lines), tables=len(body.tables))
    if body.cut:
        doc.warn("text_truncated", partial=True)
    if body.hidden_text:
        doc.warn("hidden_text_ignored")
    if not body.lines and not body.tables:
        doc.status, doc.error_code = "no_text", "no_text_found"
    return doc


class _DocxBody:
    """Collect paragraphs, and tables as rows of cell text. A nested table is text of its outer cell.

    Text a reader of the document cannot see (hidden runs, tracked deletions) is left out.
    """

    def __init__(self, max_chars: int) -> None:
        self.lines: List[Tuple[str, str]] = []
        self.tables: List[Table] = []
        self.cut = False
        self.hidden_text = False
        self._left = max_chars
        self._paragraphs: List[List[str]] = []  # a text box puts paragraphs inside a paragraph
        self._capture = False
        self._hidden_run = False
        self._table_depth = 0
        self._rows: List[Tuple[int, List[str]]] = []
        self._row: List[str] = []
        self._cell: List[str] = []
        self._fallback_depth = 0
        self._alt: List[bool] = []  # whether this AlternateContent already had a Choice
        self._fallback_skip: List[bool] = []
        self._span = 1
        self._merge: Optional[str] = None  # "restart" or "continue"
        self._merged: Dict[int, str] = {}  # text of the cells that are merged downwards, by column
        self._para_no = 0

    @staticmethod
    def _is_word(name: Name) -> bool:
        return "wordprocessingml" in name[0]

    def _append(self, text: str) -> None:
        if self._paragraphs:
            self._paragraphs[-1].append(text)

    def start(self, name: Name, attrs: Dict[str, str]) -> None:
        if name[1] == "AlternateContent":
            self._alt.append(False)
        elif name[1] == "Choice" and self._alt:
            self._alt[-1] = True
        elif name[1] == "Fallback":
            # Word stores the text box again for older versions. Read Fallback only when there is no Choice.
            skip = bool(self._alt and self._alt[-1])
            self._fallback_skip.append(skip)
            if skip:
                self._fallback_depth += 1
        if self._fallback_depth or not self._is_word(name):
            return
        tag = name[1]
        if tag == "p":
            self._paragraphs.append([])
        elif tag == "r":
            self._hidden_run = False
        elif tag == "vanish":
            self._hidden_run = attrs.get("val", "1").lower() not in ("0", "false", "off")
        elif tag == "t":
            if self._hidden_run:
                self.hidden_text = True
            else:
                self._capture = True
        elif tag == "tab":
            self._append("\t")
        elif tag in ("br", "cr"):
            self._append("\n")
        elif tag == "tbl":
            self._table_depth += 1
            if self._table_depth == 1:
                self._rows = []
                self._merged = {}
        elif tag == "tr" and self._table_depth == 1:
            self._row = []
        elif tag == "tc" and self._table_depth == 1:
            self._cell, self._span, self._merge = [], 1, None
        elif tag == "gridSpan" and self._table_depth == 1:
            value = attrs.get("val", "")
            self._span = min(int(value), 100) if value.isdecimal() and int(value) else 1
        elif tag == "vMerge" and self._table_depth == 1:
            self._merge = attrs.get("val", "continue")

    def end(self, name: Name) -> None:
        if name[1] == "Fallback":
            if self._fallback_skip and self._fallback_skip.pop():
                self._fallback_depth -= 1
            return
        if name[1] == "AlternateContent":
            if self._alt:
                self._alt.pop()
            return
        if self._fallback_depth or not self._is_word(name):
            return
        tag = name[1]
        if tag == "t":
            self._capture = False
        elif tag == "r":
            self._hidden_run = False
        elif tag == "p" and self._paragraphs:
            self._finish_paragraph("".join(self._paragraphs.pop()))
        elif tag == "tc" and self._table_depth == 1:
            self._finish_cell(" ".join(self._cell)[:_MAX_CELL_CHARS].strip())
        elif tag == "tr" and self._table_depth == 1:
            self._rows.append((len(self._rows) + 1, self._row))
        elif tag == "tbl":
            self._table_depth -= 1
            if self._table_depth == 0 and any(any(r) for _n, r in self._rows):
                self.tables.append(Table(f"table {len(self.tables) + 1}", self._rows))

    def text(self, chunk: str) -> None:
        if not self._capture:
            return
        if self._left <= 0:
            self.cut = True
            return
        self._append(chunk[: self._left])
        self._left -= len(chunk)

    def _finish_cell(self, text: str) -> None:
        column = len(self._row)
        self._row.append(text)
        if self._merge == "continue" and column in self._merged:
            _fill_down([self._row], self._merged[column], column)
        elif self._merge == "restart":
            self._merged[column] = text
        else:
            self._merged.pop(column, None)
        self._row.extend([""] * (self._span - 1))

    def _finish_paragraph(self, text: str) -> None:
        if self._table_depth:
            if text.strip():
                self._cell.append(re.sub(r"\s+", " ", text).strip())
            return
        self._para_no += 1
        for part in text.split("\n"):
            if part.strip():
                self.lines.append((f"paragraph {self._para_no}", part.strip()))
