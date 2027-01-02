"""Shared data structures for attachment extraction."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .safety import ERROR_MESSAGES

EXTRACTION_FORMAT = "jev-attachment-extraction-v1"

FIELD_NAMES: Tuple[str, ...] = (
    "part_names",
    "part_numbers",
    "materials",
    "quantities",
    "tolerances",
    "surface_finishes",
    "drawings",
    "delivery_dates",
    "destinations",
    "incoterms",
    "certifications",
)

LINE_ITEM_FIELDS: Tuple[str, ...] = (
    "part_name",
    "part_number",
    "drawing",
    "material",
    "quantity",
    "unit",
    "quantity_period",     # "year" when the list gives annual usage
    "tolerance",
    "surface_finish",
    "specification",
    "delivery_date",
)

STATUSES: Tuple[str, ...] = (
    "ok",                  # everything within the limits was read
    "partial",             # some content was skipped; see warnings
    "no_text",             # readable file without text (scan or photo)
    "unsupported",
    "encrypted",
    "rejected",            # a safety limit or check refused the file
    "dependency_missing",  # an optional reader is not installed
    "timeout",
    "failed",
    "skipped",             # not attempted
)


@dataclass
class Table:
    """Rows of cell text. ``location`` names the sheet, page, or table."""

    location: str
    rows: List[Tuple[int, List[str]]]


@dataclass
class Document:
    """What a reader produced, before RFQ fields are looked for."""

    lines: List[Tuple[str, str]] = field(default_factory=list)  # (location, text)
    tables: List[Table] = field(default_factory=list)
    part_names: List[str] = field(default_factory=list)  # from CAD metadata
    metadata: Dict[str, Any] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)
    status: str = "ok"
    error_code: Optional[str] = None
    ocr_used: bool = False

    def warn(self, code: str, *, partial: bool = False) -> None:
        if code not in self.warnings:
            self.warnings.append(code)
        if partial and self.status == "ok":
            self.status = "partial"


class Deadline:
    """Soft deadline inside the worker, so a slow file returns what was read so far."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self._end - time.monotonic())

    def passed(self) -> bool:
        return time.monotonic() >= self._end


def error_object(code: Optional[str]) -> Optional[Dict[str, str]]:
    return {"code": code, "message": ERROR_MESSAGES[code]} if code else None


def new_result(
    *,
    filename: str,
    size_bytes: int,
    sha256: Optional[str],
    status: str,
    kind: str = "unknown",
    error_code: Optional[str] = None,
    ocr_requested: bool = False,
) -> Dict[str, Any]:
    """An extraction result with every key present, so callers never need to check for keys."""
    return {
        "format": EXTRACTION_FORMAT,
        "filename": filename,
        "kind": kind,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "status": status,
        "error": error_object(error_code),
        "warnings": [],
        "metadata": {},
        "fields": {name: [] for name in FIELD_NAMES},
        "line_items": [],
        "ocr": {"requested": bool(ocr_requested), "used": False},
        "quote_hints": {
            "thickness": False,
            "tooling": False,
            "power_supply": False,
            "specification": False,
            "machine_model": False,
        },
        "content_is_untrusted": True,
    }
