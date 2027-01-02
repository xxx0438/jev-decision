"""Resource limits for attachment extraction.

Every limit has a safe default. A few can be changed by the operator through environment
variables, but never beyond the ceilings in ``_ENV_LIMITS``. Callers of the MCP tool cannot
change any limit.
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, replace
from typing import Any, Dict, Mapping, Optional, Tuple

MIB = 1024 * 1024


@dataclass(frozen=True)
class AttachmentLimits:
    max_file_bytes: int = 25 * MIB
    max_pdf_pages: int = 50
    max_sheets: int = 20
    max_rows: int = 5_000
    max_columns: int = 100
    max_text_chars: int = 200_000
    # Office files are ZIP archives: entry count, unpacked size and compression ratio.
    max_archive_entries: int = 2_000
    max_archive_entry_bytes: int = 50 * MIB
    max_archive_total_bytes: int = 100 * MIB
    max_compression_ratio: int = 200
    # Output size.
    max_values_per_field: int = 50
    max_line_items: int = 200
    # OCR.
    max_ocr_pages: int = 10
    max_ocr_pixels: int = 40_000_000
    # Worker process.
    timeout_sec: float = 20.0
    ocr_timeout_sec: float = 60.0
    max_memory_bytes: int = 1024 * MIB
    # One email.
    max_attachments_per_message: int = 20
    max_message_seconds: float = 60.0

    def timeout_for(self, ocr: bool) -> float:
        return self.ocr_timeout_sec if ocr else self.timeout_sec

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AttachmentLimits":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "AttachmentLimits":
        env = os.environ if env is None else env
        changes: Dict[str, Any] = {}
        for name, (field, minimum, maximum, factor) in _ENV_LIMITS.items():
            raw = (env.get(name) or "").strip()
            if not raw:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if not minimum <= value <= maximum:
                # Also false for NaN. Out-of-range values keep the default instead of removing the limit.
                continue
            default = getattr(cls, field)
            scaled = value * factor
            changes[field] = scaled if isinstance(default, float) else int(scaled)
        return replace(cls(), **changes)


# name: (field, minimum, maximum, factor)
_ENV_LIMITS: Dict[str, Tuple[str, float, float, int]] = {
    "JEV_ATTACHMENT_MAX_MB": ("max_file_bytes", 1, 100, MIB),
    "JEV_ATTACHMENT_MAX_PAGES": ("max_pdf_pages", 1, 500, 1),
    "JEV_ATTACHMENT_TIMEOUT_SEC": ("timeout_sec", 1, 300, 1),
    "JEV_ATTACHMENT_OCR_MAX_PAGES": ("max_ocr_pages", 1, 50, 1),
    "JEV_ATTACHMENT_OCR_TIMEOUT_SEC": ("ocr_timeout_sec", 1, 600, 1),
}
