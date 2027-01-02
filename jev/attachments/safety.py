"""Safety checks shared by the attachment readers.

Errors carry a fixed code and a fixed message. Parser exceptions are never copied into a
result or a log, because their text can quote the attachment.
"""

from __future__ import annotations

import io
import os
import re
import stat
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from xml.parsers import expat

from .limits import AttachmentLimits

ERROR_MESSAGES: Dict[str, str] = {
    "empty_file": "The attachment is empty.",
    "file_too_large": "The attachment is larger than the configured size limit.",
    "unsupported_type": "This file type is not supported for content extraction.",
    "unrecognized_content": "The file content does not match a supported format.",
    "encrypted_document": "The document is password protected.",
    "corrupt_document": "The file is damaged or is not a valid file of its type.",
    "no_text_layer": "The PDF has no text layer. Turn on OCR to read scanned pages.",
    "image_without_ocr": "Images have no text layer. Turn on OCR to read text from them.",
    "no_text_found": "No readable text was found.",
    "unsafe_archive_path": "The Office file contains an entry with an unsafe path.",
    "duplicate_archive_entry": "The Office file contains the same entry twice.",
    "too_many_archive_entries": "The Office file contains more entries than the configured limit.",
    "content_too_large": "The file would unpack to more data than the configured limit.",
    "suspicious_compression_ratio": "The Office file has an unusually high compression ratio.",
    "unsupported_archive_compression": "The Office file uses an unsupported compression method.",
    "xml_dtd_not_allowed": "The Office file contains a DTD or entity declaration, which is not allowed.",
    "pdf_reader_not_installed": "PDF text needs the optional pypdf package: python3 -m pip install pypdf",
    "xls_reader_not_installed": "Legacy .xls files need the optional xlrd package: python3 -m pip install xlrd",
    "time_limit": "Extraction took longer than the time limit and was stopped.",
    "memory_limit": "Extraction needed more memory than the limit and was stopped.",
    "worker_failed": "The extraction process ended without a usable result.",
    "message_time_budget": "Skipped: the time budget for this email's attachments was used up.",
    "too_many_attachments": "Skipped: the email has more attachments than the configured limit.",
    "extraction_disabled": "Attachment extraction is turned off (JEV_ATTACHMENT_EXTRACTION).",
}


class ExtractionStop(Exception):
    """A controlled stop: a result status plus a fixed error code. Never carries content."""

    def __init__(self, status: str, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class AttachmentPathError(ValueError):
    """A requested attachment path was refused. ``code`` is machine-readable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# File names and paths
# ---------------------------------------------------------------------------

# Control characters, zero-width and bidirectional marks, blank fillers, variation selectors, and
# Unicode tag characters. They can hide text from a person while a program or a model still reads
# it. Lone surrogates cannot be written as UTF-8.
_INVISIBLE_RE = re.compile(
    "[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5"
    "\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ud800-\udfff\ufe00-\ufe0f\ufeff\uffa0"
    "\ufff9-\ufffb\U000e0000-\U000e01ef]"
)


def strip_invisible(text: str) -> str:
    return _INVISIBLE_RE.sub("", text)


def clean_strings(value: Any) -> Any:
    """Remove hidden characters from every string of a JSON value."""
    if isinstance(value, str):
        return strip_invisible(value)
    if isinstance(value, list):
        return [clean_strings(v) for v in value]
    if isinstance(value, dict):
        return {strip_invisible(k): clean_strings(v) for k, v in value.items()}
    return value


def safe_filename(name: Any) -> str:
    """Display name only: no directories, no control or bidirectional characters, bounded length."""
    text = strip_invisible(str(name or "")).replace("\\", "/")
    text = re.sub(r"\s+", " ", text.rsplit("/", 1)[-1]).strip()
    if text in ("", ".", ".."):
        return "attachment"
    if len(text) > 180:
        stem, dot, ext = text.rpartition(".")
        text = f"{stem[:160]}{dot}{ext[:12]}" if dot and len(ext) <= 12 else text[:180]
    return text


_MAX_PATH_CHARS = 4_096
_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_BINARY", 0)
)


def open_attachment(raw: Any, roots: Sequence[Path]) -> Tuple[int, str]:
    """Open a regular file inside one of ``roots``. Returns its descriptor and its name.

    Symbolic links are resolved first, so a link inside an allowed folder that points outside is
    refused. Whether a file outside the allowed folders exists is not revealed.
    """
    if not isinstance(raw, str) or not raw.strip():
        raise AttachmentPathError("validation_error", "'path' must be a non-empty string.")
    if "\x00" in raw or len(raw) > _MAX_PATH_CHARS or re.search("[\ud800-\udfff]", raw):
        raise AttachmentPathError("validation_error", "'path' is not a valid file path.")
    inside_any = False
    for root in roots:
        real_root = os.path.realpath(str(root))
        if os.path.dirname(real_root) == real_root:
            continue  # "/" or a drive root would allow every file
        candidate = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(real_root, raw))
        if not _is_inside(candidate, real_root):
            continue
        inside_any = True
        try:
            fd = _open_beneath(real_root, os.path.relpath(candidate, real_root).split(os.sep))
        except FileNotFoundError:
            continue
        except OSError:
            raise AttachmentPathError("file_not_readable", "The file could not be opened.") from None
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            raise AttachmentPathError("not_a_file", "'path' is not a regular file.")
        if info.st_nlink > 1:
            # A hard link can name a file that lives outside the allowed folder.
            os.close(fd)
            raise AttachmentPathError("path_not_allowed", "'path' is not read because the file has another hard link.")
        return fd, os.path.basename(candidate)
    if inside_any:
        raise AttachmentPathError("file_not_found", "No such file in the allowed attachment folders.")
    raise AttachmentPathError(
        "path_not_allowed",
        "'path' is outside the allowed attachment folders. Put the file in the attachments folder next to "
        "the database, set JEV_ATTACHMENT_DIRS in the server environment, or pass content_base64.",
    )


def _is_inside(candidate: str, root: str) -> bool:
    try:
        return candidate != root and os.path.commonpath([candidate, root]) == root
    except ValueError:  # different drives on Windows
        return False


def _open_beneath(root: str, parts: Sequence[str]) -> int:
    """Open ``root/parts`` one folder at a time without following links.

    The path was resolved before. A folder that is swapped for a link after that is refused here,
    because every step starts from the folder that is already open.
    """
    if os.open not in os.supports_dir_fd or not hasattr(os, "O_NOFOLLOW"):  # pragma: no cover - Windows
        return os.open(os.path.join(root, *parts), _OPEN_FLAGS)
    folder_flags = _OPEN_FLAGS | os.O_DIRECTORY
    folder = os.open(root, folder_flags)
    try:
        for part in parts[:-1]:
            inner = os.open(part, folder_flags, dir_fd=folder)
            os.close(folder)
            folder = inner
        return os.open(parts[-1], _OPEN_FLAGS, dir_fd=folder)
    finally:
        os.close(folder)


def open_local_file(path: str) -> Tuple[int, str]:
    """Open a file that the person at the command line named."""
    try:
        fd = os.open(os.path.realpath(path), _OPEN_FLAGS)
    except OSError:
        raise AttachmentPathError("file_not_readable", "The file could not be opened.") from None
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise AttachmentPathError("not_a_file", "'path' is not a regular file.")
    return fd, os.path.basename(os.path.realpath(path))


# ---------------------------------------------------------------------------
# ZIP container (XLSX, DOCX)
# ---------------------------------------------------------------------------

_RATIO_CHECK_FLOOR = 1024 * 1024
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def normalize_member_name(name: str) -> str:
    """Return a clean relative member name, or stop on absolute paths and '..' parts."""
    clean = name.replace("\\", "/")
    parts = clean.split("/")
    if clean.startswith("/") or _DRIVE_RE.match(clean) or "\x00" in clean or ".." in parts:
        raise ExtractionStop("rejected", "unsafe_archive_path")
    return "/".join(p for p in parts if p not in ("", "."))


class SafeZip:
    """Read members of an Office file from memory with entry, size, and ratio limits.

    Nothing is ever written to disk, and only members that a reader asks for are unpacked.
    """

    def __init__(self, data: bytes, limits: AttachmentLimits) -> None:
        self._limits = limits
        self._budget = limits.max_archive_total_bytes
        self._check_directory_size(data)
        try:
            self._zip = zipfile.ZipFile(io.BytesIO(data))
            infos = self._zip.infolist()
        except (zipfile.BadZipFile, NotImplementedError, ValueError, OSError, EOFError):
            raise ExtractionStop("failed", "corrupt_document") from None
        if len(infos) > limits.max_archive_entries:
            raise ExtractionStop("rejected", "too_many_archive_entries")
        total = 0
        self._members: Dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            name = normalize_member_name(info.filename)
            if not name or info.is_dir():
                continue
            if info.flag_bits & 0x1:
                raise ExtractionStop("encrypted", "encrypted_document")
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                # bz2 and lzma members can expand without a bound on each read.
                raise ExtractionStop("rejected", "unsupported_archive_compression")
            if name in self._members:
                raise ExtractionStop("rejected", "duplicate_archive_entry")
            if info.file_size > limits.max_archive_entry_bytes:
                raise ExtractionStop("rejected", "content_too_large")
            if (
                info.file_size > _RATIO_CHECK_FLOOR
                and info.file_size > limits.max_compression_ratio * max(1, info.compress_size)
            ):
                raise ExtractionStop("rejected", "suspicious_compression_ratio")
            total += info.file_size
            self._members[name] = info
        if total > limits.max_archive_total_bytes:
            raise ExtractionStop("rejected", "content_too_large")

    def _check_directory_size(self, data: bytes) -> None:
        """Reject a huge central directory before ``zipfile`` builds an object per entry."""
        end = data.rfind(b"PK\x05\x06")
        if end < 0 or end + 22 > len(data):
            raise ExtractionStop("failed", "corrupt_document")
        entries = int.from_bytes(data[end + 10:end + 12], "little")
        directory_bytes = int.from_bytes(data[end + 12:end + 16], "little")
        if entries > self._limits.max_archive_entries or directory_bytes > self._limits.max_archive_entries * 1024:
            raise ExtractionStop("rejected", "too_many_archive_entries")

    def names(self) -> List[str]:
        return list(self._members)

    def __contains__(self, name: str) -> bool:
        return name in self._members

    def read(self, name: str) -> bytes:
        """Unpack one member. The declared size is not trusted: bytes are counted while reading."""
        info = self._members[name]
        chunks: List[bytes] = []
        size = 0
        try:
            with self._zip.open(info) as fh:
                while True:
                    chunk = fh.read(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    self._budget -= len(chunk)
                    if size > self._limits.max_archive_entry_bytes or self._budget < 0:
                        raise ExtractionStop("rejected", "content_too_large")
                    chunks.append(chunk)
        except ExtractionStop:
            raise
        except Exception:
            raise ExtractionStop("failed", "corrupt_document") from None
        return b"".join(chunks)


# ---------------------------------------------------------------------------
# XML
# ---------------------------------------------------------------------------

Name = Tuple[str, str]  # (namespace, local name)


def parse_xml(
    data: bytes,
    *,
    start: Optional[Callable[[Name, Dict[str, str]], None]] = None,
    end: Optional[Callable[[Name], None]] = None,
    text: Optional[Callable[[str], None]] = None,
) -> None:
    """Stream-parse XML without DTDs, entities, or external references."""

    def refuse(*_args: Any) -> None:
        raise ExtractionStop("rejected", "xml_dtd_not_allowed")

    def split(raw: str) -> Name:
        ns, _, local = raw.rpartition("\n")
        return ns, local

    parser = expat.ParserCreate(namespace_separator="\n")
    parser.buffer_text = True
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.ExternalEntityRefHandler = refuse
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    if start is not None:
        parser.StartElementHandler = lambda raw, attrs: start(
            split(raw), {k.rpartition("\n")[2]: v for k, v in attrs.items()}
        )
    if end is not None:
        parser.EndElementHandler = lambda raw: end(split(raw))
    if text is not None:
        parser.CharacterDataHandler = text
    try:
        parser.Parse(data, True)
    except expat.ExpatError:
        raise ExtractionStop("failed", "corrupt_document") from None
