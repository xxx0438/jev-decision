"""Local RFQ content extraction from email attachments.

PDF (text layer), XLSX, XLS, CSV, and DOCX files give part names, materials, quantities,
tolerances, surface finish, drawings, delivery date, destination, Incoterms, and
certifications. STEP, IGES, DXF, and DWG files give basic metadata. OCR for scans and photos is
optional and local.

- Each file is parsed in a separate, resource-limited process (``runner``, ``worker``).
- Macros, scripts, and formulas are never run. Nothing is uploaded.
- Attachment content is never logged. Errors are fixed codes.
- ``pypdf`` (PDF) and ``xlrd`` (XLS) are optional; the other formats need only the standard library.
"""

from .limits import AttachmentLimits
from .model import EXTRACTION_FORMAT, FIELD_NAMES, LINE_ITEM_FIELDS, STATUSES
from .runner import (
    AttachmentPart,
    attachment_dirs,
    extract_bytes,
    extract_local_file,
    extract_message,
    extract_parts,
    extract_path,
    extraction_enabled,
    ocr_enabled,
)
from .safety import AttachmentPathError, safe_filename

__all__ = [
    "AttachmentLimits",
    "AttachmentPart",
    "AttachmentPathError",
    "EXTRACTION_FORMAT",
    "FIELD_NAMES",
    "LINE_ITEM_FIELDS",
    "STATUSES",
    "attachment_dirs",
    "extract_bytes",
    "extract_local_file",
    "extract_message",
    "extract_parts",
    "extract_path",
    "extraction_enabled",
    "ocr_enabled",
    "safe_filename",
]
