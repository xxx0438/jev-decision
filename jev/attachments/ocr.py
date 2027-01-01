"""Optional local OCR with Tesseract (Apache-2.0). Off unless it is asked for.

Scanned PDF pages are first rendered with ``pdftoppm`` from Poppler (GPL, a separate program).
Both run locally as child processes of the extraction worker. File names from the email are
never passed to them: input files get fixed names inside the worker's private directory.
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

from .limits import AttachmentLimits
from .model import Deadline, Document
from .safety import ExtractionStop

_LANGS_RE = re.compile(r"^[A-Za-z_]{2,20}(?:\+[A-Za-z_]{2,20}){0,7}$")
_DEFAULT_LANGS = ("eng", "chi_sim")
_RENDER_LONG_SIDE = 4000  # pixels; about 340 dpi for A4, and a bound for oversized drawing sheets
_MIN_SIDE = 150  # smaller pictures are usually signature logos
_IMAGE_SUFFIX = {"png": "png", "jpeg": "jpg", "tiff": "tif", "bmp": "bmp", "gif": "gif", "webp": "webp"}


@dataclass(frozen=True)
class OcrOptions:
    tesseract: str
    pdftoppm: Optional[str]
    languages: str
    work_dir: Path

    @property
    def can_render_pdf(self) -> bool:
        return self.pdftoppm is not None


def find_ocr(work_dir: Path, languages: Optional[str] = None) -> Optional[OcrOptions]:
    """Locate the OCR programs. Returns None if Tesseract is not installed."""
    tesseract = shutil.which("tesseract")
    if tesseract is None:
        return None
    if languages and _LANGS_RE.match(languages):
        chosen = languages
    else:
        installed = _installed_languages(tesseract)
        chosen = "+".join(lang for lang in _DEFAULT_LANGS if lang in installed) or "eng"
    return OcrOptions(tesseract, shutil.which("pdftoppm"), chosen, work_dir)


def _installed_languages(tesseract: str) -> List[str]:
    out = _run([tesseract, "--list-langs"], 10.0)
    return [line.strip() for line in (out or "").splitlines()[1:]]


def _run(command: List[str], timeout: float) -> Optional[str]:
    """Run a program without a shell. Its error output is dropped: it can quote the document."""
    if timeout <= 0:
        return None
    try:
        done = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=timeout, check=False, env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else None


def _recognize(path: Path, deadline: Deadline, options: OcrOptions) -> Optional[str]:
    return _run([options.tesseract, str(path), "stdout", "-l", options.languages], deadline.remaining())


def read_pdf_page(data: bytes, page: int, deadline: Deadline, options: OcrOptions) -> Optional[str]:
    source = options.work_dir / "input.pdf"
    if not source.exists():
        source.write_bytes(data)
    target = options.work_dir / "page"
    image = options.work_dir / "page.png"
    rendered = _run(
        [
            str(options.pdftoppm), "-png", "-gray", "-singlefile", "-scale-to", str(_RENDER_LONG_SIDE),
            "-f", str(page), "-l", str(page), str(source), str(target),
        ],
        deadline.remaining(),
    )
    if rendered is None or not image.is_file():
        return None
    try:
        return _recognize(image, deadline, options)
    finally:
        image.unlink()


def read_image(
    data: bytes, fmt: str, limits: AttachmentLimits, deadline: Deadline, requested: bool,
    options: Optional[OcrOptions],
) -> Document:
    """Image metadata, and its text if OCR was asked for."""
    size = image_size(data, fmt)
    doc = Document(status="no_text", metadata={"format": fmt})
    if size is not None:
        doc.metadata.update(width=size[0], height=size[1])
    if not requested:
        doc.error_code = "image_without_ocr"
        return doc
    doc.error_code = "no_text_found"
    if options is None:
        doc.warn("ocr_unavailable")
        return doc
    if size is None:
        doc.warn("image_size_unknown")
        return doc
    if size[0] * size[1] > limits.max_ocr_pixels:
        raise ExtractionStop("rejected", "file_too_large")
    if min(size) < _MIN_SIDE:
        doc.warn("image_too_small_for_ocr")
        return doc
    path = options.work_dir / f"image.{_IMAGE_SUFFIX[fmt]}"
    path.write_bytes(data)
    text = _recognize(path, deadline, options)
    if text is None:
        doc.warn("time_limit_reached" if deadline.passed() else "ocr_failed")
        return doc
    doc.ocr_used = True
    doc.lines = [("image (OCR)", line) for line in text.splitlines() if line.strip()]
    if doc.lines:
        doc.status, doc.error_code = "ok", None
    return doc


# ---------------------------------------------------------------------------
# Image dimensions from the header, without decoding pixels
# ---------------------------------------------------------------------------


def image_size(data: bytes, fmt: str) -> Optional[Tuple[int, int]]:
    try:
        size = {
            "png": _png_size, "gif": _gif_size, "bmp": _bmp_size,
            "jpeg": _jpeg_size, "tiff": _tiff_size, "webp": _webp_size,
        }[fmt](data)
    except (struct.error, IndexError, KeyError):
        return None
    return size if size and size[0] > 0 and size[1] > 0 else None


def _png_size(data: bytes) -> Optional[Tuple[int, int]]:
    return struct.unpack(">II", data[16:24]) if data[12:16] == b"IHDR" else None


def _gif_size(data: bytes) -> Tuple[int, int]:
    return struct.unpack("<HH", data[6:10])


def _bmp_size(data: bytes) -> Tuple[int, int]:
    if int.from_bytes(data[14:18], "little") == 12:
        return struct.unpack("<HH", data[18:22])
    width, height = struct.unpack("<ii", data[18:26])
    return abs(width), abs(height)


def _jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        if marker in (0x01, *range(0xD0, 0xD9)):
            i += 2
            continue
        i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _tiff_size(data: bytes) -> Optional[Tuple[int, int]]:
    order = "<" if data[:2] == b"II" else ">"
    offset = struct.unpack(order + "I", data[4:8])[0]
    count = struct.unpack(order + "H", data[offset:offset + 2])[0]
    found = {}
    for n in range(min(count, 200)):
        entry = data[offset + 2 + n * 12:offset + 14 + n * 12]
        tag, kind = struct.unpack(order + "HH", entry[:4])
        if tag in (256, 257):
            found[tag] = struct.unpack(order + ("H" if kind == 3 else "I"), entry[8:10] if kind == 3 else entry[8:12])[0]
    return (found[256], found[257]) if len(found) == 2 else None


def _webp_size(data: bytes) -> Optional[Tuple[int, int]]:
    chunk = data[12:16]
    if chunk == b"VP8X":
        return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8 ":
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    return None
